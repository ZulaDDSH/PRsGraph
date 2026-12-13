import contextlib
import importlib.util
import types
import unittest
from pathlib import Path
from unittest import mock

SPEC = importlib.util.spec_from_file_location("train_lora", Path(__file__).resolve().parent.parent / "tools" / "train" / "train_lora.py")
train = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(train)


def row(repo, pr, finding, answer="drop", title="Magic number"):
    prompt = f"Repository {repo}. Draft finding on a.py: {title} (kind style, severity low). Keep or drop?"
    return {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": prompt}, {"role": "assistant", "content": answer}],
            "meta": {"repo": repo, "pr": pr, "finding": finding, "outcome": "ignored"}}


class Split(unittest.TestCase):
    def rows(self):
        out = []
        for pr in range(1, 11):
            for reviewer in range(2):
                out.append(row("o/a", pr, f"F{reviewer}", title=f"Finding on pull request {pr}"))
        return out

    def test_a_pull_request_is_never_on_both_sides(self):
        train_rows, held, prs = train.split(self.rows(), 0.2, 7)
        self.assertEqual(prs, 2)
        self.assertEqual(len(held), 4)
        self.assertFalse({train.group_of(r) for r in train_rows} & {train.group_of(r) for r in held})
        self.assertEqual(len(train_rows) + len(held), 20)

    def test_the_same_finding_from_two_reviewers_stays_together_and_no_prompt_crosses(self):
        rows = self.rows() + [row("o/b", 1, "F1", title="Finding on pull request 1")]
        train_rows, held, _ = train.split(rows, 0.3, 3)
        self.assertFalse({r["messages"][1]["content"] for r in train_rows} & {r["messages"][1]["content"] for r in held})

    def test_near_duplicate_title_and_different_path_do_not_cross_the_split(self):
        rows = self.rows()
        training, held, _ = train.split(rows, 0.2, 7)
        target = held[0]
        title = target["messages"][1]["content"].split(": ", 1)[1].split(" (kind", 1)[0]
        repo, number = train.group_of(training[0])
        duplicate = row(repo, number, "F9", title=title + " handler")
        duplicate["messages"][1]["content"] = duplicate["messages"][1]["content"].replace("a.py", "other/path.py")
        filtered, held_again, _ = train.split(rows + [duplicate], 0.2, 7)
        self.assertEqual(held, held_again)
        self.assertNotIn(duplicate, filtered)
        self.assertEqual(train.split(rows + [duplicate], 0.2, 7), train.split(rows + [duplicate], 0.2, 7))

    def test_near_duplicate_matching_preserves_numbered_distinctions(self):
        held = row("o/a", 1, "F1", title="Reject 3 missing headers")
        kind, words = train.finding_terms(held)
        index = {(kind, word): {frozenset(words)} for word in words}
        same = row("o/b", 2, "F1", title="Reject 3 missing request headers")
        different = row("o/b", 2, "F1", title="Reject 4 missing request headers")
        self.assertTrue(train.near_duplicate(same, index))
        self.assertFalse(train.near_duplicate(different, index))
        malformed = row("o/b", 2, "F1")
        malformed["messages"][1]["content"] = "not a finding prompt"
        self.assertIsNone(train.finding_terms(malformed))
        self.assertFalse(train.near_duplicate(malformed, index))

    def test_unicode_titles_do_not_cross_pr_and_path_split(self):
        for title, extra in (("Проверка отсутствующих заголовков запроса", "обработчика"),
                             ("Vérifier accès à mémoire", "libérée"),
                             ("检查 缺失 请求 标头", "处理")):
            with self.subTest(title=title):
                rows = self.rows()
                training, held, _ = train.split(rows, 0.2, 7)
                target = held[0]
                target["messages"][1]["content"] = row("o/a", 1, "F1", title=title)["messages"][1]["content"]
                repo, number = train.group_of(training[0])
                duplicates = [row(repo, number, "F9", title=text) for text in (title, title + " " + extra)]
                for duplicate in duplicates:
                    duplicate["messages"][1]["content"] = duplicate["messages"][1]["content"].replace("a.py", "other/path.py")
                unrelated = row(repo, number, "F10", title="Удаление временных файлов диска")
                filtered, held_again, _ = train.split(rows + duplicates + [unrelated], 0.2, 7)
                self.assertEqual(held, held_again)
                for duplicate in duplicates:
                    self.assertNotIn(duplicate, filtered)
                self.assertIn(unrelated, filtered)

    def test_unicode_normalization_case_and_numbers(self):
        held = row("o/a", 1, "F1", title="VÉRIFIER accès mémoire ٣")
        kind, words = train.finding_terms(held)
        self.assertIn("vérifier", words)
        index = {(kind, word): {frozenset(words)} for word in words}
        same = row("o/b", 2, "F2", title="ve\u0301rifier acce\u0300s mémoire ٣ libérée")
        self.assertTrue(train.near_duplicate(same, index))
        different = row("o/b", 2, "F2", title="vérifier accès mémoire ٤ libérée")
        self.assertFalse(train.near_duplicate(different, index))
        self.assertIsNone(train.finding_terms(row("o/a", 1, "F1", title="mémoire")))

    def test_unspaced_cjk_titles_do_not_cross_split(self):
        title = "检查请求处理时缺失的必要标头"
        rows = self.rows()
        training, held, _ = train.split(rows, 0.2, 7)
        held[0]["messages"][1]["content"] = row("o/a", 1, "F1", title=title)["messages"][1]["content"]
        repo, number = train.group_of(training[0])
        duplicates = [row(repo, number, "F9", title=text) for text in (title, title + "检查")]
        for duplicate in duplicates:
            duplicate["messages"][1]["content"] = duplicate["messages"][1]["content"].replace("a.py", "other/path.py")
        controls = [row(repo, number, "F10", title=text) for text in ("删除磁盘上的临时文件", "检查请求处理时错误的缓存策略")]
        filtered, held_again, _ = train.split(rows + duplicates + controls, 0.2, 7)
        self.assertEqual(held, held_again)
        for duplicate in duplicates:
            self.assertNotIn(duplicate, filtered)
        for control in controls:
            self.assertIn(control, filtered)

    def test_cjk_bigrams_keep_order_and_adjacent_numbers(self):
        for title in ("请求处理遗漏必要标头3个", "リクエスト処理の必須ヘッダー3個", "요청처리필수헤더누락3개"):
            with self.subTest(title=title):
                kind, words = train.finding_terms(row("o/a", 1, "F1", title=title))
                index = {(kind, word): {frozenset(words)} for word in words}
                self.assertIn("3", words)
                self.assertTrue(train.near_duplicate(row("o/b", 2, "F2", title=title), index))
                self.assertFalse(train.near_duplicate(row("o/b", 2, "F2", title=title.replace("3", "4")), index))
        self.assertNotEqual(train.finding_terms(row("o/a", 1, "F1", title="请求处理")),
                            train.finding_terms(row("o/a", 1, "F1", title="处理请求")))
        self.assertEqual(train.finding_terms(row("o/a", 1, "F1", title="内存"))[1], {"内存"})

    def test_kana_prolonged_sound_mark_does_not_absorb_numbers(self):
        for original, changed in (("3", "4"), ("12", "13"), ("٣", "٤")):
            with self.subTest(number=original):
                title = "リクエスト処理の必須ヘッダー" + original + "個"
                kind, words = train.finding_terms(row("o/a", 1, "F1", title=title))
                self.assertIn("ダー", words)
                self.assertIn(original, words)
                self.assertNotIn("ー" + original, words)
                index = {(kind, word): {frozenset(words)} for word in words}
                self.assertTrue(train.near_duplicate(row("o/b", 2, "F2", title=title), index))
                self.assertFalse(train.near_duplicate(row("o/b", 2, "F2", title=title.replace(original, changed)), index))

    def test_the_split_is_deterministic(self):
        first = train.split(self.rows(), 0.2, 7)
        self.assertEqual(first, train.split(self.rows(), 0.2, 7))
        self.assertNotEqual({train.group_of(r) for r in first[1]}, {train.group_of(r) for r in train.split(self.rows(), 0.2, 8)[1]})

    def test_too_few_pull_requests_hold_nothing_back(self):
        rows = [row("o/a", n, "F1") for n in range(1, train.MIN_GROUPS)]
        self.assertEqual(train.split(rows, 0.5, 1), (rows, [], 0))
        self.assertEqual(train.split(self.rows(), 0, 1)[1:], ([], 0))

    def test_rows_without_meta_are_grouped_by_prompt(self):
        plain = [dict(row("o/a", None, "F1", title=f"Title {n}"), meta=None) for n in range(8)] * 2
        train_rows, held, groups = train.split(plain, 0.25, 1)
        self.assertEqual((len(held), groups), (4, 2))
        self.assertFalse({r["messages"][1]["content"] for r in train_rows} & {r["messages"][1]["content"] for r in held})


class WordTokenizer:
    def apply_chat_template(self, messages, tokenize):
        return " ".join(m["content"] for m in messages)

    def __call__(self, text, add_special_tokens):
        return {"input_ids": text.split()}


class Fit(unittest.TestCase):
    def test_a_long_prompt_keeps_its_label_at_the_documented_256_limit(self):
        long_title = " ".join(f"w{n}" for n in range(240))
        rows = [row("o/a", 1, "F1", "drop: " + " ".join(["because"] * 30), title=long_title)]
        out, shortened, left_out = train.fit(rows, WordTokenizer(), 256)
        self.assertEqual((shortened, left_out), (1, []))
        self.assertEqual(out[0]["messages"][2]["content"], "drop")
        self.assertLessEqual(train.token_count(WordTokenizer(), out[0]["messages"]), 256)

    def test_an_example_whose_question_fills_the_limit_is_left_out_and_counted(self):
        rows = [row("o/a", 1, "F1", "drop", title=" ".join(["w"] * 300)), row("o/a", 2, "F1", "keep, lower to low severity. The team said: fine")]
        out, shortened, left_out = train.fit(rows, WordTokenizer(), 256)
        self.assertEqual((len(out), shortened, left_out), (1, 0, rows[:1]))
        self.assertEqual(out[0], rows[1])

    def test_the_decision_is_what_comes_before_the_reason(self):
        self.assertEqual([train.decision(a) for a in ("drop: the team left it", "drop. The team said: ok", "keep, lower to low severity. The team said: x", "keep")],
                         ["drop", "drop", "keep, lower to low severity", "keep"])


class FakeBatch(dict):
    def to(self, device):
        return self


class FakeIds:
    shape = (1, 2)


class FakeModel:
    def __init__(self, training=True):
        self.training, self.modes = training, []

    def eval(self):
        self.training = False

    def train(self):
        self.training = True

    def generate(self, **kw):
        self.modes.append(self.training)
        return [[0, 0, 1]]


class FakeTokenizer:
    eos_token_id = 0

    def apply_chat_template(self, messages, tokenize, add_generation_prompt):
        return "prompt"

    def __call__(self, prompt, return_tensors):
        return FakeBatch(input_ids=FakeIds())

    def decode(self, ids, skip_special_tokens):
        return "keep"


class Accuracy(unittest.TestCase):
    def measure(self, model):
        torch = types.SimpleNamespace(no_grad=contextlib.nullcontext)
        with mock.patch.dict("sys.modules", {"torch": torch}):
            return train.accuracy(model, FakeTokenizer(), [row("o/a", 1, "F1", "keep"), row("o/a", 2, "F1", "drop")], "cpu")

    def test_the_model_is_in_evaluation_mode_while_it_answers_and_the_mode_is_restored(self):
        model = FakeModel(training=True)
        self.assertEqual(self.measure(model), 0.5)
        self.assertEqual(model.modes, [False, False])
        self.assertTrue(model.training)

    def test_a_model_already_in_evaluation_mode_stays_there(self):
        model = FakeModel(training=False)
        self.measure(model)
        self.assertEqual((model.modes, model.training), ([False, False], False))

    def test_no_rows_means_no_accuracy(self):
        with mock.patch.dict("sys.modules", {"torch": types.SimpleNamespace(no_grad=contextlib.nullcontext)}):
            self.assertIsNone(train.accuracy(FakeModel(), FakeTokenizer(), [], "cpu"))


if __name__ == "__main__":
    unittest.main()
