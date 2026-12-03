"""Run 20 independent survival requests through the installed production worker."""
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from ai_worker import ChatWorker
from tools.eval_survival_ai import SCENARIOS


def main():
    original = urllib.request.urlopen
    worker = ChatWorker(persistent=True)
    try:
        for title, prompt in SCENARIOS[:20]:
            worker.clear()
            start = time.monotonic()
            metrics = dict(ttft=None, tokens=0, generation_ms=0, peak_rss_kib=0, parts=[])
            class Stream:
                def __init__(self, response):
                    self.response, self.headers = response, response.headers
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    self.response.close()
                def __iter__(self):
                    for line in self.response:
                        if line.startswith(b'data:') and line[5:].strip() != b'[DONE]':
                            event = json.loads(line[5:])
                            choice = (event.get('choices') or [{}])[0]
                            if choice.get('delta', {}).get('content') and metrics['ttft'] is None:
                                metrics['ttft'] = time.monotonic()-start
                            if choice.get('finish_reason'):
                                metrics['parts'].append([choice['finish_reason'],None,{}])
                            if metrics['parts'] and (event.get('usage') or event.get('timings')):
                                timing = event.get('timings', {})
                                metrics['tokens'] += timing.get('predicted_n',0)
                                metrics['generation_ms'] += timing.get('predicted_ms',0)
                                metrics['parts'][-1][1:] = [event.get('usage'),timing]
                        yield line

            def observe(request, **kwargs):
                response = original(request, **kwargs)
                if getattr(request,'full_url','').endswith('/chat/completions'):
                    return Stream(response)
                return response
            with patch('urllib.request.urlopen', observe):
                worker.submit(prompt)
                while worker.thread.is_alive():
                    if worker.process:
                        rss = subprocess.run(['ps','-o','rss=','-p',str(worker.process.pid)],capture_output=True,text=True)
                        if rss.stdout.strip():
                            metrics['peak_rss_kib'] = max(metrics['peak_rss_kib'],int(rss.stdout))
                    worker.thread.join(.1)
            if worker.error:
                raise RuntimeError(worker.error)
            print(json.dumps(dict(scenario=title, answer=worker.messages[-1][1], latency=worker.response_seconds, **metrics)), flush=True)
    finally:
        worker.close()

if __name__ == '__main__':
    main()
