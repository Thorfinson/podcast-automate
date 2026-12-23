"""No request that carries a key follows a redirect. urllib's own handler repeats every header at the new address, so
an answer ``302`` would hand the key to whatever host it names; ``openrouter.NoRedirect`` ends the request instead.
Every adapter is sent to a local server that redirects to a second one: the first sees the key (the request is the real
one), the second must see nothing. CORE's download, which does follow redirects, is in ``test_source_types``."""
import ast
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from pydantic import BaseModel

from podcast_automate import elevenlabs_speech, google_speech, jev, openrouter, speech, web_search
from podcast_automate.errors import AppError
from podcast_automate.models import RuntimeSettings

KEY = "test-key-that-must-stay-here"
PACKAGE = Path(openrouter.__file__).parent


class Answer(BaseModel):
    text: str


class RedirectTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.redirected, self.reached = [], []
        target = self.serve(self.reached, 200, {})
        self.url = self.serve(self.redirected, 302, {"Location": target + "/collect"}) + "/api"
        # A proxy of the machine must not come between the test and its own servers.
        environment = patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})
        environment.start()
        self.addCleanup(environment.stop)

    def serve(self, seen, status, headers):
        """A server on this computer that notes each request's headers in ``seen``; returns its address."""

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append(dict(self.headers.items()))
                self.send_response(status)
                for name, value in {**headers, "Content-Length": "0"}.items():
                    self.send_header(name, value)
                self.end_headers()

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_the_key_stays_with_the_provider_it_was_sent_to(self):
        settings = RuntimeSettings(text_timeout_seconds=30)
        requests = {
            "OpenRouter text": (openrouter, "ENDPOINT", lambda: openrouter.OpenRouterAdapter(
                settings, model="vendor/test-model", api_key=KEY).structured(
                    "Eine Frage", Answer, self.root / "call", prompt_version="test")),
            "Jev": (jev, "DECISIONS_ENDPOINT", lambda: jev.JevClient(KEY, timeout=30).decide("Stand", ["Frage?"])),
            "Perplexity": (web_search, "ENDPOINT", lambda: web_search.PerplexitySearch(KEY).search(["Suche"])),
            "Gemini through OpenRouter": (speech, "SPEECH_ENDPOINT", lambda: speech.GeminiSpeech(
                KEY, timeout=30).request("Hallo", "Kore", self.root)),
            "Gemini through Google": (google_speech, "GOOGLE_SPEECH_ENDPOINT", lambda: google_speech.GoogleSpeech(
                KEY, timeout=30).request({"input": "Hallo"}, self.root)),
            "ElevenLabs": (elevenlabs_speech, "ELEVENLABS_ENDPOINT", lambda: elevenlabs_speech.ElevenLabsSpeech(
                KEY, timeout=30).request({"inputs": []}, self.root)),
            "ElevenLabs voices": (elevenlabs_speech, "VOICES_ENDPOINT", lambda: elevenlabs_speech.account_voices(
                KEY, timeout=30)),
        }
        for name, (module, endpoint, send) in requests.items():
            with self.subTest(name):
                self.redirected.clear()
                self.reached.clear()
                with patch.object(module, endpoint, self.url), self.assertRaises(AppError):
                    send()
                self.assertEqual(len(self.redirected), 1)
                self.assertTrue(any(KEY in value for value in self.redirected[0].values()))
                self.assertEqual(self.reached, [])

    def test_a_new_request_cannot_forget_it(self):
        """Every opener in the package refuses redirects. The two exceptions: ``sources`` follows them under its own
        rule (``PublicRedirect``), and the Studio asks its own address, without a key, whether it already runs."""
        openers, plain = [], []
        for path in sorted(PACKAGE.glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call):
                    continue
                called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
                if called == "build_opener" and path.stem != "sources":
                    openers.append(path.stem)
                    self.assertEqual([ast.unparse(argument) for argument in node.args], ["NoRedirect()"],
                                     f"{path.name}:{node.lineno}")
                elif called == "urlopen":
                    plain.append(path.stem)
        self.assertGreaterEqual(set(openers),
                                {"openrouter", "jev", "web_search", "speech", "google_speech", "elevenlabs_speech"})
        self.assertEqual(plain, ["studio"])


if __name__ == "__main__":
    unittest.main()
