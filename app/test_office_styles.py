"""Checks the Director Office's styles live in office.css, included after chat.css, and none of them are left in chat.css."""
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parent
STYLES = APP / "frontend" / "styles"
CHAT = (STYLES / "chat.css").read_text(encoding="utf-8")
OFFICE = (STYLES / "office.css").read_text(encoding="utf-8")
TEMPLATE = (APP / "page.html").read_text(encoding="utf-8")


class OfficeStyles(unittest.TestCase):
    def test_the_office_styles_are_not_in_chat_css(self):
        self.assertNotIn(".ch-office", CHAT)
        for name in ("ch-shift-card", "ch-shift-cols", "ch-shift-item", "ch-shift-field", "ch-sla-", "ch-charts-grid", "ch-dm-"):
            self.assertNotIn(name, CHAT)

    def test_the_styles_the_chat_still_uses_stay_in_chat_css(self):
        for rule in (".ch-panel{", ".ch-rows{", ".ch-sec-title{", ".ch-chart-card{", ".ch-donut-svg{", ".ch-leg-row{"):
            self.assertIn(rule, CHAT)

    def test_the_office_styles_are_in_office_css(self):
        for rule in (".ch-office-cols{", ".ch-office-panel{", ".ch-office-stage{", ".ch-office-comms-grid{",
                     ".ch-office-fleet-grid{", ".ch-office-grid{", ".ch-office-col{", ".ch-office-top-cards{",
                     ".ch-office-panel .ch-rows{", ".ch-shift-cols{", ".ch-shift-list{", ".ch-charts-grid{",
                     ".ch-sla-grid{", ".ch-sla-row{", ".ch-dm-feed{"):
            self.assertIn(rule, OFFICE)

    def test_office_css_is_included_after_chat_css(self):
        self.assertEqual(TEMPLATE.count("<!-- include: styles/office.css -->"), 1)
        self.assertGreater(TEMPLATE.index("<!-- include: styles/office.css -->"),
                           TEMPLATE.index("<!-- include: styles/chat.css -->"))
        self.assertIn("@media (max-width:1150px){.ch-office-cols", OFFICE)
        self.assertNotIn(".ch-office-cols,.ch-office-grid", CHAT)
