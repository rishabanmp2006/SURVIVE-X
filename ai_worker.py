"""Bounded, cancellable local llama.cpp chat worker (Stage 6.6.5.1 LFM Turbo)."""
from collections import deque
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from chat import DEFAULT_MODEL_PATH, DEFAULT_SYSTEM_PROMPT, estimate_tokens, extract_explicit_constraints

SERVER = os.environ.get('SURVIVEX_LLAMA_SERVER') or shutil.which('llama-server') or '/opt/homebrew/bin/llama-server'
MODEL = os.environ.get('SURVIVEX_MODEL', DEFAULT_MODEL_PATH)

REPLY_STYLE = " Up to 3 brief plain steps (~45 words) unless detail asked; no intro or recap."
NEXT_PART = "Continue from cutoff: missing new steps only, keep numbering, no recap."

_HELP_FLAG_CACHE = {}


def _probe_server_flags(server_path):
    """Inspect supported optional flags on llama-server --help once per real llama binary."""
    if 'llama' not in os.path.basename(str(server_path)).lower():
        return set()
    try:
        st = os.stat(server_path)
        key = (server_path, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (server_path, 0, 0)
    if key in _HELP_FLAG_CACHE:
        return _HELP_FLAG_CACHE[key]
    flags = set()
    try:
        res = subprocess.run([server_path, '--help'], capture_output=True, text=True, timeout=4)
        help_txt = (res.stdout or '') + (res.stderr or '')
        for flag in (
            '--threads-batch', '--batch-size', '--ubatch-size',
            '--cache-prompt', '--cache-ram',
            '--checkpoint-min-step', '--ctx-checkpoints',
            '--spec-type', '--spec-ngram-simple-size-n', '--spec-ngram-simple-size-m',
            '--spec-draft-n-max', '--flash-attn', '--no-warmup',
        ):
            if flag in help_txt:
                flags.add(flag)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        pass
    _HELP_FLAG_CACHE[key] = flags
    return flags


def output_budget(prompt):
    # Give explicitly long answers room to finish a list before a part boundary.
    count = re.search(r'\b(?:list|give|name)\s+(\d{1,3})\b', prompt, re.I)
    return 256 if (count and int(count.group(1)) >= 6) or re.search(
        r'\b(?:detailed|in detail|comprehensive)\b', prompt, re.I) else 128


# Source: https://www.cdc.gov/water-emergency/about/index.html
WATER_FACTS = (
    "Use sealed bottled water if available.",
    "Do not rely on boiling if fuel or chemical contamination is suspected; pick another source.",
    "Clarify muddy water first, then bring to a rolling boil for 1 minute (3 minutes above 6,500 ft); cool covered.",
)


def water_reference_needed(prompt):
    # Water sourcing/purification queries: guide accuracy without suppressing practical steps.
    return bool(re.search(
        r'\b(?:purify|filter|clarify|treat|boil|disinfect|drink(?:ing)?|potable|safe|muddy|murky|creek|stream|rainwater)\b.*\bwater\b'
        r'|\bwater\b.*\b(?:purify|filter|clarify|treat|boil|disinfect|drink(?:ing)?|potable|muddy|murky|safe)\b',
        prompt, re.I
    ))


# Small offline cues for common field hazards. Match the current question only.
# NPS outdoor emergency guidance, NWS lightning safety, CDC water/heat/smoke
# guidance, Red Cross first aid and Poison Control wild-berry guidance.
FIELD_NOTES = (
    (r'lost|separated|stranded|fog', "Stop in a visible safe spot; stay put rather than descending blind, and signal location."),
    (r'cold|shivering|shelter|stay warm', "Block wind/rain and insulate from ground with dry material; worsening shivering or confusion needs urgent rescue."),
    (r'signal rescuers|signal for help|rescuers|battery', "Use repeated calls or high-contrast ground markers; send coordinates/status first if phone works, then save battery."),
    (r'bleeding', "Apply firm continuous direct pressure with hand or cloth; call emergency help immediately for heavy bleeding."),
    (r'ankle|wrist|sprain', "Rest and support injured joint; avoid weight. Seek care for deformity, numbness or loss of use."),
    (r'hot sun|heat exhaustion', "Move to shade, stop exertion, cool skin, sip safe water if alert; confusion or collapse needs emergency cooling."),
    (r'ration|thirst', "Minimize exertion and sun; drink safe water according to thirst while seeking supply or signaling rescue."),
    (r'berr(?:y|ies)|wild mushrooms', "Never eat unidentified plants/mushrooms; sight and taste cannot confirm safety."),
    (r'lightning|thunderstorm', "Leave ridges immediately for a substantial building or hard-top vehicle; avoid isolated trees and overhangs."),
    (r'wildfire|wildland smoke', "Evacuate toward cleaner air via safe routes and limit exertion; cloth does not block fine smoke."),
)


# Limit free-form improvisation for a single recognized immediate hazard.
# The model chooses applicable follow-up guidance. Other subjects, mixed hazards
# and explicit detail/continuation requests retain ordinary generation.
FIRST_ACTIONS = (
    (r'\b(?:is bleeding|bleeding heavily|won.t stop bleeding)\b',
     "For an actively bleeding wound, apply firm, continuous direct pressure with a hand or clean cloth.",
     "Keep pressure on the wound.", "For heavy or uncontrolled bleeding, summon emergency help immediately while maintaining pressure."),
    (r'\b(?:lightning|thunderstorm)\b',
     "Leave exposed ridges and head for a substantial building or enclosed hard-topped vehicle if reachable.",
     "Outside, avoid isolated trees, overhangs and water.", "Remain sheltered for 30 minutes after the last thunder."),
    (r'\b(?:eat|eating)\b.*\b(?:wild|unknown|unidentified) (?:berries|mushrooms)\b',
     "Leave unidentified berries and mushrooms uneaten. Tasting them cannot establish safety.",
     "Prioritize safe water and shelter.", "If someone has already eaten them, contact poison control or emergency services when possible."),
    (r'\b(?:dizzy|weak|faint)\b.*\b(?:hot sun|extreme heat)\b',
     "Stop exertion, move into shade and begin cooling your skin.",
     "Sip safe water only if alert and able to swallow.", "Confusion, collapse or worsening symptoms require urgent help and continued cooling."),
    (r'\bwildfire smoke\b',
     "Follow evacuation instructions and move toward cleaner air if the route is safe.",
     "Limit exertion and avoid dense smoke.", "Seek urgent help for severe breathing difficulty or chest pain."),
)


def first_action_grammar(prompt):
    matches = [row[1:] for row in FIRST_ACTIONS if re.search(row[0], prompt, re.I)]
    if len(matches) != 1 or output_budget(prompt) > 128 or not re.search(
            r'what (?:should|can|do)|should I|immediate|how (?:do|can|should) I', prompt, re.I):
        return None
    lead, detail, escalation = matches[0]
    # Both safety-critical instructions are mandatory; allow either ordering.
    alternatives = (detail + " " + escalation, escalation + " " + detail)
    return ("root ::= " + json.dumps(lead + " ") + " (" +
            " | ".join(json.dumps(option) for option in alternatives) + ")")


def new_lines(previous, piece, *, ordered_steps=False):
    """Remove standalone duplicate items; preserve numbers, negation and qualifications."""
    seen = set()

    def key(line):
        item = re.match(r'^\s*(?:\d+[.)]|[-*•])\s+(.+)', line)
        body = item.group(1) if item else line
        words = re.findall(r"[\w]+|[^\w\s]", body.casefold().strip().rstrip('.'))
        if item:
            # Only fold interchangeable opening verbs. Keep the rest in order.
            if words and words[0] in ('pack', 'carry', 'bring'):
                words[0] = 'carry'
            if words[:2] in (['carry', 'a'], ['carry', 'an']):
                del words[1]
        prefix = line[:item.start(1)].strip() if item and ordered_steps else bool(item)
        return (prefix, tuple(words))

    for line in previous.splitlines():
        if line.strip():
            seen.add(key(line))
    kept = []
    removed = False
    for line in piece.splitlines():
        sentences = re.split(r'(?<=[.!?])\s+(?=[A-Z])', line)
        unique = []
        for sentence in sentences:
            if unique and len(sentence.split()) >= 4 and sentence == unique[-1]:
                removed = True
            else:
                unique.append(sentence)
        if len(unique) != len(sentences):
            line = ' '.join(unique)
        signature = key(line)
        if line.strip() and signature in seen:
            removed = True
            continue
        if line.strip():
            seen.add(signature)
        kept.append(line)
    return '\n'.join(kept).strip(), removed


def _valid_boiling_guidance(lower_text):
    """Accept standard boiling phrasing (rolling boil or explicit 1-3+ min boil duration)."""
    if re.search(r'rolling boil.{0,35}(?:1|one|3|three)\s*min', lower_text):
        return True
    return bool(re.search(
        r'\bboil(?:ing)?\s+(?:water|it|liquid|vigorously|rapidly|hard)?\s*(?:for\s+)?(?:at\s+least\s+)?(?:1|one|3|three|1\s*(?:-|to)\s*3)\s*min',
        lower_text,
    ))


def _read_proc_rss_kb(pid):
    if type(pid) is not int or pid <= 0:
        return None
    status_path = Path(f"/proc/{pid}/status")
    try:
        if status_path.is_file():
            for line in status_path.read_text(errors='ignore').splitlines():
                if line.startswith('VmRSS:'):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return int(parts[1])
    except OSError:
        pass
    return None


def read_completion_stream(response, cancelled, preview):
    pieces = []
    reason = None
    usage = {}
    timings = {}
    done = False
    first_token_at = None
    try:
        for line in response:
            if cancelled.is_set():
                raise InterruptedError("Generation cancelled")
            if not line.startswith(b'data:'):
                continue
            payload = line[5:].strip()
            if payload == b'[DONE]':
                done = True
                break
            event = json.loads(payload)
            if event.get('error'):
                raise RuntimeError("Inference server reported a stream error")
            usage = event.get('usage') or usage
            timings = event.get('timings') or timings
            for choice in event.get('choices', []):
                delta = choice.get('delta', {}).get('content')
                if delta:
                    if reason:
                        raise ValueError("Content after terminal choice")
                    if first_token_at is None:
                        first_token_at = time.monotonic()
                    pieces.append(delta)
                    preview(''.join(pieces))
                if choice.get('finish_reason'):
                    if reason is not None and choice['finish_reason'] != reason:
                        raise ValueError("Conflicting terminal choices")
                    reason = choice['finish_reason']
    except (OSError, ValueError, EOFError, http.client.IncompleteRead):
        done = False
    if reason is None and not cancelled.is_set():
        raise RuntimeError('Stream ended without completion reason')
    return {
        'choices': [{'finish_reason': reason, 'message': {'content': ''.join(pieces)}}],
        'usage': usage,
        'timings': timings,
        'first_token_at': first_token_at,
        'interrupted': not done or reason is None,
    }


class ChatWorker:
    def __init__(self, server=SERVER, model=MODEL, *, persistent=None, idle_timeout=None):
        self.server, self.model = shutil.which(server) or server, model
        self.persistent = (os.environ.get("SURVIVEX_AI_PERSISTENT", "1") != "0") if persistent is None else persistent
        self.idle_timeout = float(os.environ.get("SURVIVEX_AI_IDLE_SECONDS", "180")) if idle_timeout is None else idle_timeout
        if self.idle_timeout <= 0:
            raise ValueError("Idle timeout must be positive")
        self.base = None
        self.idle_timer = None
        self.closed = False
        self.status = 'READY'
        self.error = ''
        self.history = []
        self.constraints = []
        self.answer_context = ""
        self.messages = []
        self.pending_prompt = ""
        self.streaming_text = ""
        self.last_stream_update = 0.0
        self.process = None
        self.thread = None
        self.cancelled = threading.Event()
        self.lock = threading.Lock()
        self.started = 0
        self.startup_seconds = None
        self.response_seconds = None
        self.server_logs = deque(maxlen=80)
        self._log_lock = threading.Lock()
        self._log_thread = None
        self._cache_reset_needed = False
        self.last_metrics = {}

    def recent_logs(self):
        with self._log_lock:
            return list(self.server_logs)

    def _drain_stderr(self, stream):
        try:
            for raw in iter(stream.readline, b''):
                if not isinstance(raw, (bytes, bytearray)):
                    break
                line = raw.decode('utf-8', errors='replace').rstrip()
                if line:
                    with self._log_lock:
                        self.server_logs.append(line[:240])
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def _server_config(self):
        threads = os.environ.get('SURVIVEX_AI_THREADS', '4')
        batch_threads = os.environ.get('SURVIVEX_AI_BATCH_THREADS', threads)
        batch_size = os.environ.get('SURVIVEX_AI_BATCH_SIZE', '128')
        ubatch_size = os.environ.get('SURVIVEX_AI_UBATCH_SIZE', '64')
        ctx_size = os.environ.get('SURVIVEX_AI_CTX_SIZE', '1024')
        parallel = os.environ.get('SURVIVEX_AI_PARALLEL', '1')
        cache_prompt = (os.environ.get('SURVIVEX_AI_CACHE_PROMPT', '1') != '0')
        return {
            'threads': threads,
            'batch_threads': batch_threads,
            'batch_size': batch_size,
            'ubatch_size': ubatch_size,
            'ctx_size': ctx_size,
            'parallel': parallel,
            'cache_prompt': cache_prompt,
        }

    def _build_server_cmd(self, port, cfg):
        cmd = [
            self.server, '-m', self.model, '-ngl', '0',
            '-t', cfg['threads'], '-c', cfg['ctx_size'],
            '--parallel', cfg['parallel'],
            '--host', '127.0.0.1', '--port', str(port),
            '--reasoning', 'off',
        ]
        supported = _probe_server_flags(self.server)
        if '--threads-batch' in supported:
            cmd.extend(['-tb', cfg['batch_threads']])
        if '--batch-size' in supported:
            cmd.extend(['-b', cfg['batch_size']])
        if '--ubatch-size' in supported:
            cmd.extend(['-ub', cfg['ubatch_size']])
        if '--cache-prompt' in supported and cfg['cache_prompt']:
            cmd.append('--cache-prompt')
        cram = os.environ.get('SURVIVEX_AI_CACHE_RAM')
        if cram and '--cache-ram' in supported:
            cmd.extend(['-cram', cram])
        cms = os.environ.get('SURVIVEX_AI_CMS')
        if cms and '--checkpoint-min-step' in supported:
            cmd.extend(['-cms', cms])
        ctxcp = os.environ.get('SURVIVEX_AI_CTX_CHECKPOINTS')
        if ctxcp and '--ctx-checkpoints' in supported:
            cmd.extend(['-ctxcp', ctxcp])
        fa = os.environ.get('SURVIVEX_AI_FLASH_ATTN')
        if fa and '--flash-attn' in supported:
            cmd.extend(['-fa', fa])
        if os.environ.get('SURVIVEX_AI_NO_WARMUP') == '1' and '--no-warmup' in supported:
            cmd.append('--no-warmup')
        spec_type = os.environ.get('SURVIVEX_AI_SPEC_TYPE')
        if spec_type and '--spec-type' in supported:
            cmd.extend(['--spec-type', spec_type])
            if spec_type == 'ngram-simple' and '--spec-ngram-simple-size-n' in supported:
                cmd.extend([
                    '--spec-ngram-simple-size-n', os.environ.get('SURVIVEX_AI_SPEC_N', '12'),
                    '--spec-ngram-simple-size-m', os.environ.get('SURVIVEX_AI_SPEC_M', '16'),
                    '--spec-draft-n-max', os.environ.get('SURVIVEX_AI_SPEC_DRAFT_MAX', '8'),
                ])
        return cmd

    @property
    def can_continue(self):
        return bool(self.answer_context and self.history and len(self.messages) >= 2 and
                    self.messages[-1][0] == 'AI' and not self.messages[-2][1].startswith('/forget '))

    def continue_answer(self):
        if not self.can_continue:
            return False
        return self.submit(self.history[-1], self.answer_context)

    def submit(self, prompt, previous_answer=None):
        prompt = prompt.strip()
        if self.closed or (self.thread and self.thread.is_alive()):
            return False
        with self.lock:
            if self.idle_timer:
                self.idle_timer.cancel()
                self.idle_timer = None
        if not prompt or len(prompt.encode('utf-8')) > 2048 or '<|' in prompt or '|>' in prompt:
            self.status, self.error = 'ERROR', 'Invalid or oversized input'
            return False
        if prompt.startswith('/forget '):
            target = prompt[8:].strip().casefold()
            with self.lock:
                matches = [c for c in self.constraints if c.casefold() == target]
                if not matches:
                    self.status, self.error = 'ERROR', 'Constraint not found; use exact wording'
                    return False
                self.constraints = [c for c in self.constraints if c.casefold() != target]
                self.history = [h for h in self.history if target not in h.casefold()]
                self.messages = (self.messages + [('You', prompt), ('AI', 'Constraint removed.')])[-12:]
                self._cache_reset_needed = True
                self.status, self.error = 'READY', ''
            return True
        self.cancelled.clear()
        self.error = ''
        self.pending_prompt = '' if previous_answer else prompt
        self.streaming_text = ''
        self.last_stream_update = 0.0
        with self.lock:
            warm = self.process is not None and self.process.poll() is None and self.base is not None
        self.status = 'GENERATING' if warm else 'LOADING'
        self.started = time.monotonic()
        self.thread = threading.Thread(target=self._run, args=(prompt, previous_answer), daemon=True)
        self.thread.start()
        return True

    def cancel(self):
        if self.thread and self.thread.is_alive():
            self.cancelled.set()
            with self.lock:
                self._cache_reset_needed = True
                if self.process and self.process.poll() is None:
                    self.process.terminate()
            self.pending_prompt = ''
            self.streaming_text = ''
            self.status = 'CANCELLED'

    def clear(self):
        self.cancel()
        with self.lock:
            self.history.clear()
            self.constraints.clear()
            self.messages.clear()
            self.answer_context = ""
            self.error = ''
            self._cache_reset_needed = True
        if not self.thread or not self.thread.is_alive():
            self.status = 'READY'

    @staticmethod
    def _reap(proc):
        if proc:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
            err_pipe = getattr(proc, 'stderr', None)
            if err_pipe is not None and hasattr(err_pipe, 'close'):
                try:
                    err_pipe.close()
                except OSError:
                    pass

    def _stop_server(self):
        with self.lock:
            proc = self.process
            self.process = None
            self.base = None
            self._cache_reset_needed = True
            if self.idle_timer:
                self.idle_timer.cancel()
                self.idle_timer = None
        self._reap(proc)

    def _expire(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            proc = self.process
            self.process = None
            self.base = None
            self.idle_timer = None
        self._reap(proc)

    def close(self):
        self.closed = True
        self.cancel()
        if self.thread:
            self.thread.join(timeout=3)
        self._stop_server()

    def _run(self, prompt, previous_answer=None):
        proc = None
        cfg = self._server_config()
        ctx_limit = max(256, int(cfg['ctx_size']))
        apply_calls = 0
        tok_calls = 0
        first_token_at = None
        last_timings = {}
        last_usage = {}
        try:
            if not Path(self.model).is_file() or not os.access(self.server, os.X_OK):
                raise RuntimeError('Model or llama-server missing')
            with self.lock:
                proc, base = self.process, self.base
            if proc is not None and proc.poll() is not None:
                self._stop_server()
                proc = None
            if proc is None:
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1', 0))
                    port = sock.getsockname()[1]
                base = f'http://127.0.0.1:{port}'
                with self.lock:
                    if self.cancelled.is_set() or self.closed:
                        return
                    cmd = self._build_server_cmd(port, cfg)
                    try:
                        proc = subprocess.Popen(
                            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE,
                        )
                    except TypeError:
                        # Compatible fallback for simplified subprocess mocks
                        proc = subprocess.Popen(
                            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    self.process, self.base = proc, base
                    if type(getattr(proc, 'pid', None)) is int and getattr(proc, 'stderr', None) is not None:
                        self._log_thread = threading.Thread(target=self._drain_stderr, args=(proc.stderr,), daemon=True)
                        self._log_thread.start()
                deadline = time.monotonic() + 60
                while True:
                    if self.cancelled.is_set():
                        return
                    if proc.poll() is not None:
                        logs = self.recent_logs()
                        hint = f": {logs[-1][:80]}" if logs else ""
                        raise RuntimeError(f'Model startup failed (exit {proc.returncode}){hint}')
                    if time.monotonic() > deadline:
                        raise RuntimeError('Model startup timed out')
                    try:
                        with urllib.request.urlopen(base + '/health', timeout=0.5) as response:
                            if json.load(response).get('status') == 'ok':
                                break
                    except (OSError, ValueError):
                        time.sleep(0.1)
            self.startup_seconds = time.monotonic() - self.started
            history = list(self.history[:-1] if previous_answer else self.history)
            constraints = list(self.constraints)
            for constraint in extract_explicit_constraints(prompt):
                if constraint.casefold().startswith(('without repeating', 'without repetition')):
                    continue
                if constraint not in constraints:
                    constraints.append(constraint)
            if len(constraints) > 32:
                raise RuntimeError('Too many constraints; remove or clear some')

            def post(path, data, timeout=10):
                request = urllib.request.Request(
                    base + path,
                    data=json.dumps(data).encode(),
                    headers={'Content-Type': 'application/json'},
                )
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    raw = response.read(65537)
                if len(raw) > 65536:
                    raise RuntimeError('Model output too large')
                return json.loads(raw)

            system_prompt = DEFAULT_SYSTEM_PROMPT + REPLY_STYLE
            budget = output_budget(prompt)
            water_reference = water_reference_needed(prompt)
            cues = [note for pattern, note in FIELD_NOTES if re.search(pattern, prompt, re.I)]
            if water_reference:
                cues.extend(WATER_FACTS)

            def build_messages(hist):
                standalone = re.match(r'(?:list|explain|how do I|how to|what is|ways to|steps to)\b', prompt, re.I)
                followup_ref = re.search(r'\b(?:it|that|this|they|them|instead|also|what if|more)\b', prompt, re.I)
                context = '\n'.join(
                    '- ' + h for h in hist
                    if not (standalone and not followup_ref) or not (h.endswith('?') or re.match(r'(?:list|explain)\b', h, re.I))
                )
                confirmed = 'Constraints:\n' + '\n'.join('- ' + c for c in constraints) + '\n\n' if constraints else ''
                user_msg = (
                    confirmed
                    + ('Prior context:\n' + context + '\n\n' if context else '')
                    + 'Request:\n' + prompt
                )
                if cues:
                    user_msg += '\nNotes: ' + ' '.join(cues)
                msgs = [{'role': 'system', 'content': system_prompt}, {'role': 'user', 'content': user_msg}]
                if previous_answer:
                    msgs.extend([
                        {'role': 'assistant', 'content': previous_answer},
                        {'role': 'user', 'content': NEXT_PART},
                    ])
                return msgs

            # Pre-trim oversized history locally before invoking server apply-template/tokenize
            while history:
                msgs_est = build_messages(history)
                est = sum(estimate_tokens(m['content']) for m in msgs_est) + 24
                if est <= ctx_limit - budget - 16:
                    break
                history.pop(0)

            prompt_tokens_count = 0
            while True:
                messages = build_messages(history)
                template = post('/apply-template', {'messages': messages, 'chat_template_kwargs': {'enable_thinking': False}})['prompt']
                apply_calls += 1
                tokens = post('/tokenize', {'content': template, 'add_special': True, 'parse_special': True})['tokens']
                tok_calls += 1
                prompt_tokens_count = len(tokens)
                if prompt_tokens_count <= ctx_limit - budget - 16:
                    break
                if not history and ctx_limit - prompt_tokens_count - 16 >= 64:
                    budget = min(budget, ctx_limit - prompt_tokens_count - 16)
                    break
                if not history:
                    raise RuntimeError('Input exceeds model context budget')
                history.pop(0)
            if self.cancelled.is_set():
                return

            base_messages = list(messages)
            self.status = 'GENERATING'
            text = ""
            limit_reason = ""
            self.parts = 0
            max_parts = max(1, min(3, int(os.environ.get('SURVIVEX_AI_MAX_PARTS', '2'))))
            ordered_steps = bool(re.search(r'\b(?:steps?|procedure)\b', prompt, re.I))
            skipped_fragment = False

            def stream_chat(req_messages):
                nonlocal first_token_at
                use_cache = bool(cfg['cache_prompt'] and not self._cache_reset_needed)
                data = {
                    'messages': req_messages,
                    'max_tokens': budget,
                    'temperature': 0.35,
                    'top_p': 0.9,
                    'repeat_penalty': 1.10,
                    'cache_prompt': use_cache,
                    'stream': True,
                    'stream_options': {'include_usage': True},
                    'chat_template_kwargs': {'enable_thinking': False},
                }
                if cfg['parallel'] == '1':
                    data['id_slot'] = 0
                grammar = first_action_grammar(prompt) if not previous_answer and not part else None
                if grammar:
                    data['grammar'] = grammar
                request = urllib.request.Request(
                    base + '/v1/chat/completions',
                    data=json.dumps(data).encode(),
                    headers={'Content-Type': 'application/json'},
                )
                with urllib.request.urlopen(request, timeout=120) as response:
                    headers = getattr(response, 'headers', None)
                    ctype = (headers.get('Content-Type') or '').lower() if headers else ''
                    if 'text/event-stream' not in ctype:
                        raw = response.read(65537)
                        if len(raw) > 65536:
                            raise RuntimeError('Model output too large')
                        parsed = json.loads(raw)
                        if first_token_at is None:
                            first_token_at = time.monotonic()
                        return parsed

                    def preview(piece):
                        now = time.monotonic()
                        if water_reference:
                            return
                        prev_len = len(self.streaming_text)
                        new_full = (text + ' ' + piece).strip()
                        delta_len = len(new_full) - prev_len
                        # Emit immediately on first token, then coalesce redraws cleanly (>=0.35s & >=12 chars or newline)
                        if prev_len == 0 or (now - self.last_stream_update >= 0.35 and (delta_len >= 12 or '\n' in piece[-16:])):
                            self.streaming_text = new_full
                            self.last_stream_update = now

                    res = read_completion_stream(response, self.cancelled, preview)
                    if first_token_at is None and res.get('first_token_at'):
                        first_token_at = res['first_token_at']
                    return res

            for part in range(max_parts):
                self.parts += 1
                result = stream_chat(messages)
                self._cache_reset_needed = False
                last_timings = result.get('timings') or last_timings
                last_usage = result.get('usage') or last_usage
                if self.cancelled.is_set():
                    return
                if proc.poll() is not None and proc.returncode != 0:
                    raise RuntimeError(f'Model exited ({proc.returncode})')
                choice = result['choices'][0]
                finish_reason = choice.get('finish_reason')
                interrupted = result.get('interrupted', False)
                if not interrupted and finish_reason not in ('stop', 'length'):
                    raise RuntimeError('Missing or unsupported completion reason')
                piece = choice['message']['content']
                if not isinstance(piece, str) or not piece.strip() or re.search(r'\x1b|</?think>|<\||loading model|llama_model_loader:', piece, re.I):
                    raise RuntimeError('Empty or malformed model response')
                piece = ''.join(c for c in piece if c in '\n\t' or ord(c) >= 32).strip()
                if not piece:
                    raise RuntimeError('Empty model response')
                if part and re.search(r'\b(?:and|or|a|an|the|with|for|to)\s*$', text, re.I):
                    skipped_fragment |= bool(re.match(r'^\d+[.)]\s+', piece))
                prior = '\n'.join(filter(None, (previous_answer, text)))
                overlap = next((n for n in range(min(len(text), len(piece)), 7, -1)
                                if text.endswith(piece[:n])), 0)
                join_space = bool(overlap and piece[overlap:overlap+1].isspace())
                if overlap:
                    piece = piece[overlap:]
                piece, removed = new_lines(prior, piece, ordered_steps=ordered_steps)
                if not piece:
                    limit_reason = 'no new content'
                    break
                separator = '\n' if re.match(r'^(?:\d+[.)]|[-*])\s', piece) else ' '
                text += (separator if text and (not overlap or join_space) else '') + piece
                if len(text) + len(previous_answer or '') > 8100:
                    text = text[:8100 - len(previous_answer or '')]
                    limit_reason = 'display buffer limit'
                    break
                if interrupted:
                    limit_reason = 'stream interrupted'
                    break
                if removed:
                    limit_reason = 'repeated items omitted'
                    break
                if finish_reason == 'stop':
                    break
                used = result.get('usage', {}).get('completion_tokens')
                predicted = result.get('timings', {}).get('predicted_n')
                counts = [v for v in (used, predicted) if v is not None]
                if not counts or any(type(v) is not int or v != budget for v in counts):
                    limit_reason = 'length stop without confirmed output-token exhaustion'
                    break
                limit_reason = 'token limit'
                if part + 1 >= max_parts:
                    break
                messages = base_messages + [
                    {'role': 'assistant', 'content': text},
                    {'role': 'user', 'content': NEXT_PART},
                ]
                usage_p = result.get('usage', {}).get('prompt_tokens')
                usage_c = result.get('usage', {}).get('completion_tokens')
                if type(usage_p) is int and type(usage_c) is int and usage_p > 0:
                    # Skip redundant HTTP apply-template/tokenize roundtrips when usage already reports token counts
                    est_next = usage_p + usage_c + estimate_tokens(NEXT_PART) + 12
                else:
                    template = post('/apply-template', {'messages': messages, 'chat_template_kwargs': {'enable_thinking': False}})['prompt']
                    apply_calls += 1
                    tokens = post('/tokenize', {'content': template, 'add_special': True, 'parse_special': True})['tokens']
                    tok_calls += 1
                    est_next = len(tokens)
                budget = min(output_budget(prompt), ctx_limit - est_next - 16)
                if budget < 64:
                    limit_reason = 'context limit'
                    break
                if self.cancelled.is_set():
                    return
                limit_reason = ''
            if skipped_fragment and not limit_reason:
                limit_reason = 'continuation skipped an unfinished item'
            reference_fallback = False
            if water_reference and not previous_answer:
                lower_t = text.casefold()
                notes = []
                mentions_filter = bool(re.search(r'\b(?:filter|cloth|sand|charcoal|settle|sediment)\b', lower_t))
                mentions_disinfect = bool(re.search(r'\b(?:boil|disinfect|bleach|iodine|uv|solar)\b', lower_t))
                mentions_chem = bool(re.search(r'\b(?:chemical|fuel|oil|toxin|heavy metal)\b', lower_t))
                if mentions_filter and not mentions_disinfect:
                    notes.append("Note: Cloth/sand filtering removes mud only; boil (1 min, or 3 min >6,500 ft) to kill microbes.")
                if not mentions_chem:
                    notes.append("Note: Boiling/filtering cannot remove fuel or chemical contamination.")
                # Avoid appending a correction underneath unverified boiling instructions.
                if 'boil' in lower_t and not _valid_boiling_guidance(lower_t):
                    text = '\n'.join(WATER_FACTS)
                    reference_fallback = True
                elif notes:
                    text = text.rstrip() + "\n" + " ".join(notes)
            answer_context = '\n'.join(filter(None, (previous_answer, text)))
            if limit_reason:
                text += f'\n[INCOMPLETE: {limit_reason}. Partial answer retained; choose Continue.]'
            done_at = time.monotonic()
            self.response_seconds = done_at - self.started
            self.last_metrics = {
                'prompt_tokens': last_usage.get('prompt_tokens') or prompt_tokens_count,
                'cached_tokens': last_timings.get('cache_n', 0),
                'completion_tokens': last_usage.get('completion_tokens') or last_timings.get('predicted_n', 0),
                'ttft_s': round(first_token_at - self.started, 3) if first_token_at else None,
                'prompt_ms': last_timings.get('prompt_ms'),
                'predicted_ms': last_timings.get('predicted_ms'),
                'prompt_tps': last_timings.get('prompt_per_second'),
                'gen_tps': last_timings.get('predicted_per_second'),
                'total_s': round(self.response_seconds, 3),
                'apply_template_calls': apply_calls,
                'tokenize_calls': tok_calls,
                'continuation_parts': self.parts,
                'system_prompt_chars': len(system_prompt),
                'rss_kb': _read_proc_rss_kb(getattr(proc, 'pid', None)),
                'config': cfg,
            }
            with self.lock:
                if self.cancelled.is_set():
                    return
                self.answer_context = '' if water_reference and not limit_reason else answer_context
                self.history = self.history if previous_answer else (history + [prompt])[-3:]
                self.constraints = constraints
                self.messages = (self.messages + [
                    ('You', prompt if not previous_answer else 'Continue'),
                    ('CDC reference' if reference_fallback else 'AI', text[:8192]),
                ])[-12:]
                self.pending_prompt = ''
                self.streaming_text = ''
                self.status = 'READY'
        except Exception as exc:
            if not self.cancelled.is_set():
                self.pending_prompt = ''
                self.streaming_text = ''
                self.error = str(exc)[:160] or type(exc).__name__
                self.status = 'ERROR'
        finally:
            if self.cancelled.is_set() or self.status == 'ERROR' or not self.persistent or self.closed:
                self._stop_server()
            elif proc:
                with self.lock:
                    self.idle_timer = threading.Timer(self.idle_timeout, self._expire)
                    self.idle_timer.daemon = True
                    self.idle_timer.start()
