import io
import json
import threading
import unittest
from unittest.mock import MagicMock, patch

from ai_worker import ChatWorker, first_action_grammar, read_completion_stream


class Events(io.BytesIO):
    headers = {'Content-Type': 'text/event-stream'}


def stream(reason, text='Find cover.', count=None, done=True, usage=None):
    events = [{'choices': [{'delta': {'content': text}}]},
              {'choices': [{'delta': {}, 'finish_reason': reason}]}]
    if count is not None:
        events[-1]['timings'] = {'predicted_n': count}
    if usage is not None:
        events.append({'choices': [], 'usage': {'completion_tokens': usage}})
    body = b''.join(b'data: ' + json.dumps(event).encode() + b'\n\n' for event in events)
    return Events(body + (b'data: [DONE]\n\n' if done else b''))


class CompletionTest(unittest.TestCase):
    def run_worker(self, replies, token_counts=(100,100)):
        worker = ChatWorker(server='/usr/bin/true', model=__file__)
        worker.process = MagicMock()
        worker.process.poll.return_value = None
        worker.base = 'http://localhost'
        self.addCleanup(worker.close)
        replies, sizes = iter(replies), iter(token_counts)
        requests = []

        def post(req, timeout):
            if req.full_url.endswith('/apply-template'):
                return io.BytesIO(b'{"prompt":"formatted"}')
            if req.full_url.endswith('/tokenize'):
                return io.BytesIO(json.dumps({'tokens':[0]*next(sizes)}).encode())
            requests.append(json.loads(req.data))
            return next(replies)

        with patch('ai_worker.urllib.request.urlopen', post):
            worker._run('Help me find shelter.')
        self.assertFalse(worker.error, worker.error)
        return worker.messages[-1][1], requests

    def test_llama_timings_without_usage_confirm_limit(self):
        answer, requests = self.run_worker([stream('length',count=128),stream('stop','Insulate the ground.')])
        self.assertTrue(requests[0]['stream_options']['include_usage'])
        self.assertEqual(answer,'Find cover. Insulate the ground.')

    def test_usage_only_trailer_and_context_budget(self):
        answer, requests = self.run_worker([stream('length',usage=128),stream('stop','Stay dry.')],(100,920))
        self.assertEqual(requests[1]['max_tokens'],88)
        self.assertNotIn('INCOMPLETE',answer)
        answer,_ = self.run_worker([stream('length',usage=128)],(100,975))
        self.assertIn('context limit',answer)

    def test_ambiguous_and_conflicting_counts(self):
        for response in (stream('length'),stream('length',count=128,usage=12)):
            answer,_ = self.run_worker([response])
            self.assertIn('INCOMPLETE',answer)

    def test_missing_done_or_terminal_choice_retains_partial(self):
        for response in (stream('stop',done=False),stream('length',done=False)):
            answer,_ = self.run_worker([response])
            self.assertIn('Find cover.',answer)
            self.assertIn('INCOMPLETE: stream interrupted',answer)

    def test_missing_terminal_reason_is_error(self):
        with self.assertRaisesRegex(RuntimeError, 'completion reason'):
            read_completion_stream(stream(None),threading.Event(),lambda _:None)

    def test_first_action_scope(self):
        question = "My forearm is bleeding and I have no kit. What should I do?"
        self.assertIn('direct pressure', first_action_grammar(question))
        self.assertIsNone(first_action_grammar("Explain in detail how bleeding stops."))
        self.assertIsNone(first_action_grammar(question + " There is also lightning."))

    def test_cancel_during_stream(self):
        cancel = threading.Event()
        result = read_completion_stream(stream('stop'),cancel,lambda _:cancel.set())
        self.assertTrue(result['interrupted'])
        self.assertTrue(cancel.is_set())
