"""#359: the report header names the ref given as the head and its commit."""

import unittest

from radarhound import output as output_mod
from radarhound.chunking import Chunk
from radarhound.router import Decision
from radarhound.scope import ChangedFile, Scope


def _render(head_ref):
    scope = Scope(
        base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
        files=[ChangedFile(path="f0.py", added=5, deleted=0, status="M")],
    )
    decision = Decision(review=True, depth="deep", reason="review: x")
    chunks = [Chunk(files=["f0.py"], diff_lines=5)]
    payload = output_mod.build_payload(
        "r1", scope, decision, chunks, [], [], [], [], [],
        None, {"hunt": "fake", "verify": "fake"}, 2.5, head_ref=head_ref,
    )
    return payload, output_mod.render_markdown(payload, chunks, scope)


class HeadRefHeaderTest(unittest.TestCase):
    def test_a_branch_name_gets_a_head_line(self):
        payload, text = _render("main")
        self.assertEqual(payload["head_ref"], "main")
        self.assertIn("Head: main (hhhhhhh)", text.splitlines())

    def test_a_bare_sha_or_no_ref_gets_no_head_line(self):
        for ref in ("a" * 40, "abc1234", None, ""):
            payload, text = _render(ref)
            self.assertFalse(
                any(line.startswith("Head:") for line in text.splitlines()),
                ref,
            )


if __name__ == "__main__":
    unittest.main()
