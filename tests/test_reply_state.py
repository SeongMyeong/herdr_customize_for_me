import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mods/agent-browser"))


class ReplyStateTests(unittest.TestCase):
    def test_direct_final_questions_and_explicit_response_requests(self):
        from reply_state import asks_for_reply
        for text in ("변경안을 준비했습니다.\n\n**적용할까요?**",
                     "A와 B 중 어느 쪽을 원하시나요？", "진행할까요?\n\n- A. 로컬\n- B. 원격",
                     "준비를 마쳤습니다.\n- 사용할 브랜치를 알려 주세요.", "Which option do you prefer?",
                     "계속하려면 사용할 브랜치를 알려 주세요.",
                     "Please confirm whether I should continue."):
            with self.subTest(text=text):
                self.assertTrue(asks_for_reply(text))

    def test_done_work_examples_and_optional_offers(self):
        from reply_state import asks_for_reply
        for text in (None, "", "Do you agree?\nAll checks passed.", '테스트한 예제: “진행할까요?”',
                     "완료했습니다.\n\n```sh\necho '진행할까요?'\n```", "예전에 알려 주세요라고 했습니다.",
                     "필요하시면 말씀해 주세요.", "Let me know if you need anything else.",
                     "변경 사항은 [로그](https://example.com/q?next)에서 확인할 수 있습니다."):
            with self.subTest(text=text):
                self.assertFalse(asks_for_reply(text))
