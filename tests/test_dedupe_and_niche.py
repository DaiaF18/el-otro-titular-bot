import datetime
import unittest

import bot_urgentes as u


class ElOtroTitularNicheAndDedupeTests(unittest.TestCase):
    def test_feeds_and_sections_match_strict_niche(self):
        categories = {cat for _, _, cat in u.FEEDS}
        self.assertEqual(categories, {"mundo", "tecnologia", "economia"})
        self.assertNotIn("ENTRETENIMIENTO", u.VALID_GENERAL_SECTIONS)
        self.assertNotIn("CULTURA", u.VALID_GENERAL_SECTIONS)
        self.assertNotIn("NATURALEZA", u.VALID_GENERAL_SECTIONS)
        self.assertNotIn("CLIMA", u.VALID_GENERAL_SECTIONS)
        self.assertTrue({"GEOPOLÍTICA", "TECNOLOGÍA", "IA", "ECONOMÍA"}.issubset(u.VALID_GENERAL_SECTIONS))

    def test_blocks_real_historical_semantic_duplicates(self):
        now = datetime.datetime(2026, 12, 31, 6, 0, tzinfo=datetime.timezone.utc)
        history = {
            "published": [
                {
                    "date_utc": "2026-12-30T21:06:42Z",
                    "headline": "Científicos revelan que la vida en Marte podría ocultarse bajo la superficie",
                    "topic_key": "vida-marte-supervivencia-subterranea-estudio",
                },
                {
                    "date_utc": "2026-12-30T22:04:41Z",
                    "headline": "'La bola negra' hace historia y supera a 'Lo imposible' en la taquilla",
                    "topic_key": "la-bola-negra-supera-lo-imposible-taquilla",
                },
                {
                    "date_utc": "2026-12-31T00:28:14Z",
                    "headline": "Una potente tormenta invernal azota California y pone en riesgo festividades",
                    "topic_key": "tormenta-california-inundaciones-ano-nuevo",
                },
            ]
        }

        dup1, _ = u.find_duplicate_in_history(
            "vida-marte-supervivencia-subterranea-milimetros",
            "La vida en Marte podría ocultarse bajo la superficie",
            history,
            now_utc=now,
        )
        self.assertIsNotNone(dup1)

        dup2, _ = u.find_duplicate_in_history(
            "la-bola-negra-segunda-pelicula-espanola-taquillera",
            "'La bola negra' hace historia en la taquilla del cine español",
            history,
            now_utc=now,
        )
        self.assertIsNotNone(dup2)

        dup3, _ = u.find_duplicate_in_history(
            "tormenta-invernal-california-desafia-desfiles",
            "Histórica tormenta invernal en California obliga a posponer el tradicional Desfile de las Rosas",
            history,
            now_utc=now,
        )
        self.assertIsNotNone(dup3)

        fresh, _ = u.find_duplicate_in_history(
            "trump-firma-ley-prohibicion-vehiculos-chinos-eeuu",
            "Trump promulga ley para vetar vehículos chinos en el mercado estadounidense",
            history,
            now_utc=now,
        )
        self.assertIsNone(fresh)

    def test_prefilter_rss_removes_covered_stories_only(self):
        now = datetime.datetime(2026, 12, 31, 6, 0, tzinfo=datetime.timezone.utc)
        history = {
            "published": [
                {
                    "date_utc": "2026-12-31T01:00:00Z",
                    "headline": "Trump promulga ley para vetar vehículos chinos en el mercado estadounidense",
                    "topic_key": "trump-ley-vehiculos-chinos-eeuu",
                }
            ]
        }
        items = [
            {"id": 1, "title": "Trump firma ley para vetar vehículos chinos en EE. UU.", "category": "mundo"},
            {"id": 2, "title": "Nvidia presenta nueva generación de chips de IA para centros de datos", "category": "tecnologia"},
        ]
        kept = u.filter_duplicate_rss_items(items, history, now_utc=now)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["id"], 1)
        self.assertIn("Nvidia", kept[0]["title"])


if __name__ == "__main__":
    unittest.main()
