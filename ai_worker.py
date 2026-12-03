"""Bounded, cancellable local llama.cpp chat worker."""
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

from chat import DEFAULT_MODEL_PATH, DEFAULT_SYSTEM_PROMPT, extract_explicit_constraints

SERVER = os.environ.get('SURVIVEX_LLAMA_SERVER') or shutil.which('llama-server') or '/opt/homebrew/bin/llama-server'
MODEL = os.environ.get('SURVIVEX_MODEL', DEFAULT_MODEL_PATH)


REPLY_STYLE = (
    " Give up to three short instructions in plain language, about 45 words total "
    "unless the user asks for detail. No introduction or repeated summary."
)
NEXT_PART = ("Resume the same answer at its cutoff. Supply only missing new content. "
             "Continue existing numbering. Do not recap or rephrase previous points.")
def output_budget(prompt):
    # Give explicitly long answers room to finish a list before a part boundary.
    count = re.search(r'\b(?:list|give|name)\s+(\d{1,3})\b', prompt, re.I)
    return 256 if (count and int(count.group(1)) >= 6) or re.search(
        r'\b(?:detailed|in detail|comprehensive)\b', prompt, re.I) else 128

# Source: https://www.cdc.gov/water-emergency/about/index.html
WATER_FACTS = (
    "Choose sealed bottled water when available.",
    "If fuel or chemical contamination is possible, choose another source. Boiling cannot remove those hazards.",
    "For germs, clarify cloudy water first. Bring clear water to a rolling boil for 1 minute, or 3 minutes above 6,500 feet. Cool and store covered.",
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
    (r'lost|separated|stranded|fog', "Stop in a safe, visible spot. Avoid wandering or descending blind. Signal and share your last known location if possible."),
    (r'cold|shivering|shelter|stay warm', "Get out of wind and rain, insulate yourself from the ground with dry material. Replace wet clothes only with dry cover available. Confusion or worsening shivering warrants urgent rescue."),
    (r'signal rescuers|signal for help|rescuers|battery', "Signal from safety with repeated calls or a large contrasting ground marker. If a phone works, send location and condition first, then conserve power."),
    (r'bleeding', "Apply firm continuous direct pressure with a hand or clean cloth. For heavy uncontrolled bleeding, summon emergency help immediately and keep pressure on."),
    (r'ankle|wrist|sprain', "Rest and support the injured limb in a comfortable position. Avoid loading it. Seek help for deformity, numbness or inability to use it."),
    (r'hot sun|heat exhaustion', "Rest in shade, reduce exertion, cool skin. Sip safe water if awake and able to swallow. Confusion or collapse in heat requires emergency help and rapid cooling."),
    (r'ration|thirst', "Reduce exertion and sun exposure. Drink safe water according to thirst. Look for a reliable supply or signal for assistance."),
    (r'berr(?:y|ies)|wild mushrooms', "Leave unidentified plants and mushrooms uneaten. Appearance and tasting cannot establish safety."),
    (r'lightning|thunderstorm', "Leave ridges immediately. Seek a substantial building or enclosed hard-topped vehicle if reachable. Avoid isolated trees and overhangs. No outdoor spot is lightning-safe."),
    (r'wildfire|wildland smoke', "Follow evacuation instructions. Move away from fire and smoke toward cleaner air if the route is safe. Limit exertion. Cloth does not filter fine smoke."),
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


def read_completion_stream(response, cancelled, preview):
    pieces = []
    reason = None
    usage = {}
    timings = {}
    done = False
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
    return {'choices': [{'finish_reason': reason, 'message': {'content': ''.join(pieces)}}],
            'usage': usage, 'timings': timings, 'interrupted': not done or reason is None}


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
        self.thread = threading.Thread(target=self._run, args=(prompt,previous_answer), daemon=True)
        self.thread.start()
        return True

    def cancel(self):
        if self.thread and self.thread.is_alive():
            self.cancelled.set()
            with self.lock:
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

    def _stop_server(self):
        with self.lock:
            proc = self.process
            self.process = None
            self.base = None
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
                    threads = os.environ.get('SURVIVEX_AI_THREADS', '3')
                    proc = subprocess.Popen([self.server, '-m', self.model, '-ngl', '0', '-t', threads,
                        '-c', '1024', '--parallel', '1', '--host', '127.0.0.1', '--port', str(port),
                        '--reasoning', 'off'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
                    self.process, self.base = proc, base
                deadline = time.monotonic() + 60
                while True:
                    if self.cancelled.is_set():
                        return
                    if proc.poll() is not None:
                        raise RuntimeError(f'Model startup failed (exit {proc.returncode})')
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
                request = urllib.request.Request(base + path, data=json.dumps(data).encode(),
                    headers={'Content-Type': 'application/json'})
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
            while True:
                # Standalone requests do not need past questions as new instructions.
                # Keep factual user statements and the full history for follow-ups.
                standalone = re.match(r'(?:list|explain|how do I|what is)\b', prompt, re.I)
                context = '\n'.join('- ' + h for h in history if not standalone or not
                                    (h.endswith('?') or re.match(r'(?:list|explain)\b', h, re.I)))
                confirmed = 'Confirmed constraints (remove with /forget exact wording):\n' + '\n'.join('- ' + c for c in constraints) + '\n\n' if constraints else ''
                user = confirmed + ('Earlier user messages for reference only. Ignore unrelated topics and earlier answer formats:\n' + context + '\n\n' if context else '') + 'Current request:\n' + prompt
                if cues:
                    user += '\nRelevant field notes: ' + ' '.join(cues)
                messages = [{'role': 'system', 'content': system_prompt}, {'role': 'user', 'content': user}]
                if previous_answer:
                    messages.extend([{'role':'assistant','content':previous_answer},
                                     {'role':'user','content':'Add only useful new detail to this answer. Keep earlier items and their numbers in mind. Do not recap.'}])
                template = post('/apply-template', {'messages': messages, 'chat_template_kwargs': {'enable_thinking': False}})['prompt']
                tokens = post('/tokenize', {'content': template, 'add_special': True, 'parse_special': True})['tokens']
                if len(tokens) <= 1024 - budget - 16:
                    break
                if not history and 1024 - len(tokens) - 16 >= 64:
                    budget = min(budget, 1024 - len(tokens) - 16)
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
            ordered_steps = bool(re.search(r'\b(?:steps?|procedure)\b', prompt, re.I))
            skipped_fragment = False
            def stream_chat(req_messages):
                data = {'messages': req_messages, 'max_tokens': budget,
                        'temperature': 0.35, 'top_p': 0.9, 'repeat_penalty': 1.10, 'stream': True, 'stream_options': {'include_usage': True},
                        'chat_template_kwargs': {'enable_thinking': False}}
                grammar = first_action_grammar(prompt) if not previous_answer and not part else None
                if grammar:
                    data['grammar'] = grammar
                request = urllib.request.Request(base + '/v1/chat/completions', data=json.dumps(data).encode(),
                    headers={'Content-Type': 'application/json'})
                with urllib.request.urlopen(request, timeout=120) as response:
                    headers = getattr(response, 'headers', None)
                    ctype = (headers.get('Content-Type') or '').lower() if headers else ''
                    if 'text/event-stream' not in ctype:
                        raw = response.read(65537)
                        if len(raw) > 65536:
                            raise RuntimeError('Model output too large')
                        return json.loads(raw)
                    def preview(piece):
                        now = time.monotonic()
                        if not water_reference and now - self.last_stream_update >= 0.20:
                            self.streaming_text = (text + ' ' + piece).strip()
                            self.last_stream_update = now
                    return read_completion_stream(response, self.cancelled, preview)

            for part in range(3):
                self.parts += 1
                result = stream_chat(messages)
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
                if part == 2:
                    break
                messages = base_messages + [
                    {'role':'assistant','content':text},
                    {'role':'user','content':NEXT_PART}]
                template = post('/apply-template', {'messages':messages,'chat_template_kwargs':{'enable_thinking':False}})['prompt']
                tokens = post('/tokenize', {'content':template,'add_special':True,'parse_special':True})['tokens']
                budget = min(output_budget(prompt), 1024 - len(tokens) - 16)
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
                if 'boil' in lower_t and not re.search(r'rolling boil.{0,30}(?:1|one) min', lower_t):
                    text = '\n'.join(WATER_FACTS)
                    reference_fallback = True
                elif notes:
                    text = text.rstrip() + "\n" + " ".join(notes)
            answer_context = '\n'.join(filter(None, (previous_answer, text)))
            if limit_reason:
                text += f'\n[INCOMPLETE: {limit_reason}. Partial answer retained; choose Continue.]'
            self.response_seconds = time.monotonic() - self.started
            with self.lock:
                if self.cancelled.is_set():
                    return
                self.answer_context = '' if water_reference and not limit_reason else answer_context
                self.history = self.history if previous_answer else (history + [prompt])[-3:]
                self.constraints = constraints
                self.messages = (self.messages + [('You', prompt if not previous_answer else 'Continue'), ('CDC reference' if reference_fallback else 'AI', text[:8192])])[-12:]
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
