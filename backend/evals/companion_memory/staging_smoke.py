"""Only imported during the offline integration check."""
import json
from tests.test_mem0_native_runtime_3b import _fake_embed_768


class Offline:
    embed = staticmethod(_fake_embed_768)

    def chat(self, messages, role):
        text = "offline response"
        if role == "writer":
            fact = "User currently lives in Chennai"
            if "new_messages" in messages[1]["content"]:
                text = json.dumps({"claims":[dict(message_id="m1", quote="Naan ippo Chennai la irukken",
                                                   value=fact,kind="fact",subject="self")]})
            else:
                text = json.dumps({"memory":[{"text":fact}]})
        return text, {"prompt_tokens":20,"completion_tokens":10}
