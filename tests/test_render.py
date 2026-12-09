import unittest

from radar.render import render_html, render_text
from tests.test_domain import make_bundle


class RenderTests(unittest.TestCase):
    def test_month_only_source_is_shown_without_a_day_and_must_sit_on_the_first(self):
        bundle = make_bundle()
        bundle["items"][1]["published_precision"] = "month"
        self.assertIn("Source date: August 2026 (product)", render_text(bundle))
        self.assertIn("<strong>Source date:</strong> August 2026 |", render_html(bundle))
        self.assertIn("Source date: 2026-08-01 (product)", render_text(bundle))
        bundle["items"][1]["published_at"] = "2026-08-17"
        with self.assertRaisesRegex(ValueError, "first of the month"):
            render_text(bundle)
        bundle["items"][1]["published_at"] = "2026-08-01"
        bundle["items"][1]["published_precision"] = "year"
        with self.assertRaisesRegex(ValueError, "must be day or month"):
            render_text(bundle)

    def test_html_puts_rating_system_first_and_escapes_fields(self):
        bundle = make_bundle()
        bundle["items"][0]["title"] = '<script>alert("x")</script>'
        bundle["items"][0]["summary"] = "Use <b>only</b> if it fits."
        output = render_html(bundle, "https://forms.example.test/rate?item=1&mode=quick")
        self.assertLess(output.index("Quick rating"), output.index("Signal 1"))
        self.assertIn("1</td>", output)
        self.assertIn("5</td>", output)
        self.assertIn("queue an investigation", output)
        self.assertIn("propose an experiment only", output)
        self.assertIn("too technical", output)
        self.assertIn("RATE RAD-id SCORE REV=0 your reason", output)
        self.assertIn("RATE RAD-", output)
        self.assertIn("Source date:", output)
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", output)
        self.assertNotIn('<script>alert("x")</script>', output)
        self.assertIn("forms.example.test/rate?item=1&amp;mode=quick", output)

    def test_html_rejects_unsafe_rating_link(self):
        with self.assertRaisesRegex(ValueError, "scheme must be https"):
            render_html(make_bundle(), "javascript:alert(1)")

    def test_text_contains_rating_legend_dates_and_guidance(self):
        bundle = make_bundle()
        bundle["items"][0]["source_dates"] = {"released": "2026-07-31", "updated": "2026-08-01"}
        bundle["items"][0]["repository_evidence"] = ["commit abc123", "path radar/domain.py"]
        output = render_text(bundle)
        self.assertLess(output.index("HOW TO RATE"), output.index("1. Signal 0"))
        self.assertIn("1 - Skip: suppress similar items", output)
        self.assertIn("4 - Strong match: queue an investigation", output)
        self.assertIn("5 - Excellent: propose an experiment only", output)
        self.assertIn("Reason tags: too technical, already knew, too much effort", output)
        self.assertIn("Source date: 2026-08-01", output)
        self.assertIn("Source dates: released: 2026-07-31; updated: 2026-08-01", output)
        self.assertIn("Where it fits in your work: Read the module", output)
        self.assertIn("Repository evidence: commit abc123; path radar/domain.py", output)
        self.assertIn("Product marker: User-facing AI product", output)
        self.assertIn("Example application:", output)
        self.assertIn("Where it fits in your work: Read the module", output)
        self.assertIn("Rate this item: RATE RAD-", output)

    def test_renderers_validate_before_rendering(self):
        bundle = make_bundle()
        bundle["items"] = bundle["items"][:6]
        with self.assertRaises(ValueError):
            render_html(bundle)
        with self.assertRaises(ValueError):
            render_text(bundle)

    def test_academic_rendering_uses_research_heading_and_publication(self):
        bundle = make_bundle()
        bundle["newsletter"] = "academic"
        for number, item in enumerate(bundle["items"]):
            item["source_type"] = "academic"
            item["source_url"] = f"https://journals.example.test/paper-{number}"
            from radar.domain import stable_item_id
            item["item_id"] = stable_item_id(item["source_url"])
            item["publication"] = {"status": "published", "venue": "Systems Journal", "publication_url": item["source_url"]}
        html = render_html(bundle)
        text = render_text(bundle)
        self.assertIn("AI Research Radar", html)
        self.assertIn("Systems Journal", html)
        self.assertIn("Open publication", html)
        self.assertIn("AI Research Radar", text)
        self.assertIn("Publication: Systems Journal", text)
        self.assertIn("Proposed paper-backed product", text)


if __name__ == "__main__":
    unittest.main()
