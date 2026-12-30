"""Stand-ins for Ollama, Claude and OpenAI on this Mac, so no test ever calls a real or paid service."""
import asyncio
import json

from aiohttp import web
from aiohttp.test_utils import TestServer


NOTE = {"lemma": "", "article": "der", "kind": "noun", "translation": "man", "here": "The one who walks.",
        "grammar": "Nominative singular: he does it.", "forms": "des Mannes, die Männer", "tip": "Not the pronoun man.",
        "examples": [{"de": "Der Mann liest.", "en": "The man is reading."}],
        "phrases": [{"de": "ein alter Mann", "en": "an old man"}]}


class Services:
    def __init__(self):
        self.asked = []              # (path, headers, body) of every request
        self.reply = None            # a function (path, body) -> (status, answer) to misbehave with
        self.hold = None             # an asyncio.Event: answers wait for it

    async def start(self):
        app = web.Application()
        app.router.add_post("/{path:.*}", self.answer)
        self.server = TestServer(app)
        await self.server.start_server()
        self.url = str(self.server.make_url("/")).rstrip("/")

    async def stop(self):
        await self.server.close()

    def texts(self):
        return [self.text(p, b) for p, _, b in self.asked]

    @staticmethod
    def text(path, body):
        said = body["input"] if path == "/v1/responses" else body["messages"][-1]["content"]
        if said.startswith("<word>"):
            return said[6:].split("</word>")[0]
        return said.split("<translate>\n")[-1].split("\n</translate>")[0].split("into English:\n\n\n")[-1]

    async def answer(self, request):
        path, body = request.path, await request.json()
        self.asked.append((path, request.headers.copy(), body))
        if self.hold:
            await self.hold.wait()
        said = self.text(path, body)
        good = json.dumps({**NOTE, "lemma": said}) if self.schema(path, body) else "EN " + said
        status, d = (self.reply and self.reply(path, body)) or (200, self.good(path, body, good))
        return web.json_response(d, status=status)

    @staticmethod
    def schema(path, body):
        """The shape the answer must have, where that service expects it."""
        if path == "/api/chat":
            return body.get("format")
        if path == "/v1/messages":
            return body["output_config"].get("format", {}).get("schema")
        return body.get("text", {}).get("format", {}).get("schema")

    @staticmethod
    def good(path, body, en):
        if path == "/api/chat":
            return {"model": body["model"], "message": {"role": "assistant", "content": en}, "done": True, "done_reason": "stop"}
        if path == "/v1/messages":
            return {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "stop_sequence": None,
                    "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1},
                    "content": [{"type": "thinking", "thinking": "", "signature": "x"}, {"type": "text", "text": en}]}
        return {"id": "resp_1", "object": "response", "status": "completed", "error": None, "model": body["model"],
                "output": [{"type": "reasoning", "id": "rs_1", "summary": []},
                           {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": en}]}]}


async def until(check, what="it"):
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"never happened: {what}")
