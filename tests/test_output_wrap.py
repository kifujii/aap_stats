"""表の形式で、長い値を切らずに折り返すことの単体テスト。"""

import io
import unittest

from aapstats.output import MAX_CELL_WIDTH, Renderer, _width, _wrap


class TestWrap(unittest.TestCase):
    def test_wrap_keeps_all_text(self):
        text = "移行先の AAP にも同じ名前のものがある。" * 10
        lines = _wrap(text, MAX_CELL_WIDTH)
        self.assertGreater(len(lines), 1)
        self.assertEqual("".join(lines), text)
        self.assertTrue(all(_width(x) <= MAX_CELL_WIDTH for x in lines))

    def test_table_shows_full_message(self):
        msg = "これは途中で切られてはいけない、とても長いエラーの理由です。" * 5 + "最後の言葉"
        out = io.StringIO()
        Renderer("table", out=out).rows([{"level": "error", "message": msg}], ["level", "message"])
        text = out.getvalue()
        self.assertNotIn("…", text)
        # 折り返した行をつなぐと、元の文になる
        joined = "".join(line.split("|")[2].strip() for line in text.splitlines() if line.startswith("|") and "level" not in line)
        self.assertEqual(joined, msg)


if __name__ == "__main__":
    unittest.main()
