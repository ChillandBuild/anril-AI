"""Free stand-in for the paid models. Its writer copies the person's words, so storage, search, dates,
forgetting and isolation are exercised for real. It says nothing about how well a model does."""
import json
import re

from tests.test_mem0_native_runtime_3b import _fake_embed_768

NEW = re.compile(r"## New Messages\n(.*?)\n\n## Observation Date", re.S)


def said(messages):
    """The person's lines in Mem0's own writer request."""
    block = NEW.search(messages[-1]["content"]).group(1)
    try:
        rows = json.loads(block)
        return [r["content"] for r in rows if r.get("role") == "user"]
    except (ValueError, TypeError):
        return [x[5:].strip() for x in block.splitlines() if x.lower().startswith("user:")]


class Offline:
    embed = staticmethod(_fake_embed_768)

    def chat(self, messages, role, **_):
        text = (json.dumps({"memory": [{"text": x} for x in said(messages)]}, ensure_ascii=False)
                if role == "writer" else "[mood: calm] offline reply")
        return text, {"prompt_tokens": 0, "completion_tokens": 0}
