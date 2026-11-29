from contextlib import redirect_stdout
from copy import deepcopy
import importlib.machinery
from io import StringIO
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from pizzabench.linguistics_form import order_fingerprint

ROOT = Path(__file__).resolve().parents[1]


def build(folder):
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import build_l_annotator
    output, archive = build_l_annotator.build(Path(folder) / "L_annotator")
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("l_annotator_built", str(output / "L_annotator.pyw"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return output, archive, module


class ToolTests(unittest.TestCase):
    def test_package_is_self_contained_in_the_fixed_order_without_difficulty(self):
        with tempfile.TemporaryDirectory() as folder:
            output, archive, module = build(folder)
            self.assertTrue(archive.exists())
            data = module.EMBEDDED
            text = (output / "L_annotator.pyw").read_text(encoding="utf-8")
            self.assertNotIn("pizzabench", text.replace("scripts/build_l_annotator.py", ""))
            self.assertNotIn('"difficulty"', json.dumps(data["questions"]))
            self.assertEqual([q["id"] for q in data["questions"]], ["en100_%03d" % n for n in range(1, 101)])
            self.assertEqual([q["number"] for q in data["questions"]], list(range(1, 101)))
            for question in data["questions"]:
                self.assertEqual(set(question),
                                 {"number", "id", "order_text", "clarification_text", "order_fingerprint"})
                self.assertEqual(question["order_fingerprint"],
                                 order_fingerprint(question["order_text"], question["clarification_text"]))

    def test_rebuilding_keeps_the_earlier_bundle(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "L_annotator"
            archive = output.with_suffix(".zip")
            with zipfile.ZipFile(archive, "w") as zipped:
                zipped.writestr("L_annotator/L_annotator.pyw", "EMBEDDED = None\n")
            earlier = archive.read_bytes()
            with redirect_stdout(StringIO()) as printed:
                build(folder)
                build(folder)
            backup = Path(folder) / "L_annotator_earlier.zip"
            self.assertEqual(backup.read_bytes(), earlier)
            self.assertEqual(sorted(path.name for path in Path(folder).glob("*.zip")),
                             ["L_annotator.zip", "L_annotator_earlier.zip"])
            self.assertIn("--legacy-bundle", printed.getvalue())

    def test_a_reused_case_number_does_not_receive_the_earlier_work(self):
        with tempfile.TemporaryDirectory() as folder:
            _, _, module = build(folder)
            data = module.EMBEDDED
            first, second = (question["id"] for question in data["questions"][:2])
            state = {"initial": module.empty_form(data), "clarified": module.empty_form(data), "heard_again": True,
                     "difficulty": {"initial": "상", "clarified": "하"}}
            results = module.Results(folder, "kim", data)
            results.save(first, 1, state)
            results.save(second, 2, state)
            results.save_draft(first, state)
            original_answer, original_draft = results.answers[first], results.drafts[first]
            self.assertEqual(original_answer["order_fingerprint"], data["questions"][0]["order_fingerprint"])

            replaced = deepcopy(data)
            question = replaced["questions"][0]
            question["order_text"] = "A different order now holds number 1."
            question["order_fingerprint"] = order_fingerprint(question["order_text"], question["clarification_text"])
            later = module.Results(folder, "kim", replaced)
            self.assertEqual((sorted(later.answers), later.drafts), ([second], {}))
            self.assertEqual(later.state(first, replaced), (module.empty_state(replaced), module.REPLACED_NOTICE))
            self.assertEqual([(item["kind"], item["entry"]) for item in later.retired],
                             [("answers", original_answer), ("drafts", original_draft)])
            later.save(first, 1, state)
            self.assertEqual(later.answers[first]["order_fingerprint"], question["order_fingerprint"])

            saved = json.loads(Path(later.path).read_text(encoding="utf-8"))
            self.assertEqual(len(saved["retired"]), 2)
            restored = module.Results(folder, "kim", data)
            self.assertEqual(restored.answers[first], original_answer)
            self.assertEqual(restored.drafts[first], original_draft)

            unidentified = {key: value for key, value in original_answer.items() if key != "order_fingerprint"}
            saved = json.loads(Path(restored.path).read_text(encoding="utf-8"))
            saved.update(answers={first: unidentified}, drafts={second: dict(state)}, retired=[])
            Path(restored.path).write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
            unknown = module.Results(folder, "kim", data)
            self.assertEqual((unknown.answers, unknown.drafts), ({}, {}))
            self.assertEqual(unknown.state(first, data), (module.empty_state(data), ""))
            self.assertEqual([item["entry"] for item in unknown.retired], [unidentified, state])

    def test_an_earlier_result_file_is_never_shown_relinked_or_rewritten(self):
        try:
            import tkinter as tk
            root = tk.Tk()
        except Exception as exc:
            raise unittest.SkipTest(f"Tk unavailable: {exc}")
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                _, _, module = build(folder)
                data = module.EMBEDDED
                first, second = (question["id"] for question in data["questions"][:2])
                ticked = module.empty_form(data)
                ticked["pizzas"][0]["sides"][0]["pepperoni"] = True
                earlier = Path(folder) / "L_결과_lee.json"
                earlier.write_text(json.dumps({
                    "format": "l-annotation-v2", "form_version": data["form_version"], "annotator": "lee",
                    "answers": {second: {"number": 2, "initial": ticked, "clarified": ticked,
                                         "difficulty": {"initial": "상", "clarified": "상"}}},
                    "drafts": {first: {"initial": ticked, "clarified": None, "heard_again": False,
                                       "difficulty": {"initial": "중", "clarified": ""}}}},
                    ensure_ascii=False), encoding="utf-8")
                original = earlier.read_bytes()

                app = module.App(root, data, folder=folder)
                app.name_var.set("lee")
                app.start()
                self.assertEqual(app.index, 0)
                self.assertIn("L_결과_lee_v3.json", app.status_var.get())
                self.assertEqual(app.difficulty_vars["initial"].get(), "")
                self.assertFalse(app.sheets["initial"]["form"]["pizzas"][0]["sides"][0]["pepperoni"])
                self.assertEqual(app.case_box.cget("values")[:2], ("1번", "2번"))
                app.hear_again()
                app.stash()
                current = Path(folder) / "L_결과_lee_v3.json"
                saved = json.loads(current.read_text(encoding="utf-8"))
                self.assertEqual((saved["answers"], saved["retired"]), ({}, []))
                self.assertNotIn(True, saved["drafts"][first]["initial"]["pizzas"][0]["sides"][0].values())
                app.go(1)
                self.assertIsNone(app.sheets["clarified"]["form"])
                self.assertEqual(earlier.read_bytes(), original)

                again = module.App(root, data, folder=folder)
                again.name_var.set("lee")
                again.start()
                self.assertEqual(again.results.path, str(current))
                self.assertEqual(earlier.read_bytes(), original)
        finally:
            root.destroy()

    def test_flow_saves_both_sheets_and_difficulty_then_resumes(self):
        try:
            import tkinter as tk
            root = tk.Tk()
        except Exception as exc:
            raise unittest.SkipTest(f"Tk unavailable: {exc}")
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                _, _, module = build(folder)
                app = module.App(root, module.EMBEDDED, folder=folder)
                app.name_var.set("tester")
                app.start()
                self.assertEqual(app.difficulty_vars["initial"].get(), "")
                self.assertEqual(app.difficulty_buttons["initial"][0].cget("tristatevalue"), module.NOT_CHOSEN)
                app.save_next()
                self.assertIn("네?", app.status_var.get())
                app.sheets["initial"]["form"]["pizzas"][0]["sides"][0]["pepperoni"] = True
                app.hear_again()
                self.assertTrue(app.sheets["clarified"]["form"]["pizzas"][0]["sides"][0]["pepperoni"])
                app.set_half("clarified", app.sheets["clarified"]["form"]["pizzas"][0], True)
                app.save_next()
                self.assertIn("①", app.status_var.get())
                app.difficulty_vars["initial"].set("상")
                app.save_next()
                self.assertIn("②", app.status_var.get())
                app.difficulty_vars["clarified"].set("하")
                app.save_next()
                path = Path(folder) / "L_결과_tester.json"
                saved = json.loads(path.read_text(encoding="utf-8"))
                first, second, third = (q["id"] for q in module.EMBEDDED["questions"][:3])
                answer = saved["answers"][first]
                self.assertEqual(answer["difficulty"], {"initial": "상", "clarified": "하"})
                self.assertTrue(answer["clarified"]["pizzas"][0]["half_and_half"])
                self.assertEqual(saved["drafts"], {})
                self.assertEqual(app.index, 1)

                app.go(2)
                self.assertNotIn(second, json.loads(path.read_text(encoding="utf-8"))["drafts"])
                app.sheets["initial"]["form"]["pizzas"][0]["sides"][0]["olive"] = True
                app.difficulty_vars["initial"].set("중")
                app.close = lambda: app.stash()
                app.close()
                draft = json.loads(path.read_text(encoding="utf-8"))["drafts"][third]
                self.assertTrue(draft["initial"]["pizzas"][0]["sides"][0]["olive"])

                again = module.App(root, module.EMBEDDED, folder=folder)
                again.name_var.set("tester")
                again.start()
                self.assertEqual(again.index, 2)
                self.assertIn("불러왔습니다", again.status_var.get())
                self.assertEqual(again.difficulty_vars["initial"].get(), "중")
                self.assertIn("작성 중", again.case_box.cget("values")[2])
                again.go(0)
                self.assertEqual(again.difficulty_vars["clarified"].get(), "하")
                self.assertTrue(again.heard_again)
                self.assertIn("완료 1 / 100", again.progress_var.get())

                again.difficulty_vars["clarified"].set("중")
                again.go(1)
                self.assertIn("완료 0 / 100", again.progress_var.get())
                self.assertIn("작성 중", again.case_box.cget("values")[0])
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
