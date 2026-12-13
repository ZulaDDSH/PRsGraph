"""Checks the dashboard's nav buttons against the page registry: every page in routes.js has one button named after it, and every button names a page."""
import re
import unittest
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent / "frontend"
ROUTES = (FRONTEND / "scripts" / "routes.js").read_text(encoding="utf-8").replace("\r\n", "\n")
NAV = (FRONTEND / "views" / "navigation.html").read_text(encoding="utf-8").replace("\r\n", "\n")
OTHER = {"queue", "hist", "flow", "runtime"}


def pages():
    """Each PAGES entry's id, whether it is special, and whether it gets a nav button, in the order they are declared."""
    body = re.search(r"const PAGES = \[(.*?)\n\];", ROUTES, re.S)[1]
    for entry in body.split("\n  { ")[1:]:
        yield re.search(r'id: "(\w+)"', entry)[1], "special: true" in entry, "nav: false" not in entry


def buttons():
    """Each button or link in the nav bar, its id and its label, in the order they appear."""
    bar = re.search(r'<nav class="nav"[^>]*>(.*?)</nav>', NAV, re.S)[1]
    found = re.findall(r'<button\b[^>]*\bid="(\w+)"[^>]*>(.*?)</button>', bar, re.S)
    return dict(found + re.findall(r'<a\b[^>]*\bid="(\w+)"[^>]*>(.*?)</a>', bar, re.S))


class NavButtons(unittest.TestCase):
    def test_every_page_has_one_button_named_after_it(self):
        names = {name: (special, nav) for name, special, nav in pages()}
        self.assertGreaterEqual(len(names), 10, "PAGES no longer parses")
        found = buttons()
        for name, (special, nav) in names.items():
            with self.subTest(page=name):
                self.assertEqual(f"{name}Btn" in found, nav and not special, name)
        self.assertTrue(OTHER.isdisjoint(names))

    def test_every_button_names_a_page(self):
        names = {f"{name}Btn" for name, _special, _nav in pages()}
        self.assertEqual(set(buttons()) - names, {name + "Btn" for name in OTHER})

    def test_a_chat_view_can_be_a_page_without_a_button(self):
        body = re.search(r"const PAGES = \[(.*?)\n\];", ROUTES, re.S)[1]
        entry = next(e for e in body.split("\n  { ")[1:] if 'id: "brain"' in e)
        self.assertIn('group: "chat"', entry)
        self.assertIn("nav: false", entry)
        self.assertIn("open: r => openBrain(r.sub)", entry)

    def test_the_runtime_button_names_no_one_project(self):
        self.assertEqual(" ".join(buttons()["runtimeBtn"].split()), "Runtime status")
        self.assertNotIn("Example Repo", NAV)
        self.assertNotIn("Fallout", NAV)

    def test_every_button_says_what_it_opens(self):
        labels = [re.sub(r"\s+", " ", label).strip() for label in buttons().values()]
        self.assertTrue(all(labels), "a nav button has no label")
        self.assertEqual(len(labels), len(set(labels)), "two nav buttons share a label")
