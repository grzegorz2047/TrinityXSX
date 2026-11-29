#!/usr/bin/env python3
"""Regression tests for tools/innoextract/trinity_inno_api.cpp and patch_innoextract.py."""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parent.parent
INNO_DIR = ROOT / "tools" / "innoextract"


def resolve_language_preference(pref_list: str, installer_languages: list[str]) -> str:
    """Reference implementation matching the C++ resolver injected by patch_innoextract.py."""
    if not pref_list or not installer_languages:
        return ""
    for raw_tok in pref_list.split(","):
        tok = raw_tok.strip()
        if not tok:
            continue
        tok_low = tok.lower()
        for lang in installer_languages:
            if lang.lower() == tok_low:
                return lang
        for lang in installer_languages:
            ln_low = lang.lower()
            if (
                len(ln_low) > len(tok_low)
                and ln_low.startswith(tok_low)
                and ln_low[len(tok_low)] in ("-", "_")
            ):
                return lang
    return ""


class InnoextractLanguagePatchTests(unittest.TestCase):
    def test_api_exports_lang_and_legacy_entrypoints(self) -> None:
        api = (INNO_DIR / "trinity_inno_api.cpp").read_text(encoding="utf-8")
        self.assertIn("trinity_inno_extract_utf8_lang(", api)
        self.assertIn("trinity_inno_extract_utf8(", api)
        self.assertIn("opts.default_language = default_lang_utf8;", api)
        self.assertIn('"en-US,en-GB,en,english"', api)

    def test_patch_script_injects_language_loading_and_resolution(self) -> None:
        patcher = (INNO_DIR / "patch_innoextract.py").read_text(encoding="utf-8")
        self.assertIn("if(o.list_languages || !o.default_language.empty())", patcher)
        self.assertIn("entries |= setup::info::Languages;", patcher)
        self.assertIn("extract_options resolved_o = o;", patcher)
        self.assertIn("processed_entries processed = filter_entries(resolved_o, info);", patcher)
        # Ensure prefix check handles both '-' and '_' locale separators
        self.assertRegex(patcher, re.escape("== '-' || ln_low[tok_low.size()] == '_'"))

    def test_language_preference_resolution_avoids_last_language_overwrite(self) -> None:
        pl_pref = "pl-PL,pl,polish,en-US,en-GB,en,english"
        # Multi-language GOG installer where ja-JP appears last
        self.assertEqual(
            resolve_language_preference(pl_pref, ["en-US", "fr-FR", "pl-PL", "ja-JP"]),
            "pl-PL",
        )
        # Named language entries ("english", "polish")
        self.assertEqual(
            resolve_language_preference(pl_pref, ["english", "polish", "japanese"]),
            "polish",
        )
        # Underscore locale variant matches short prefix ("pl" -> "pl_PL")
        self.assertEqual(
            resolve_language_preference(pl_pref, ["en_US", "pl_PL", "ja_JP"]),
            "pl_PL",
        )
        # Missing preferred UI language falls back cleanly to English, never ja-JP
        self.assertEqual(
            resolve_language_preference(pl_pref, ["en-US", "de-DE", "ja-JP"]),
            "en-US",
        )
        # Exact match wins over prefix match when earlier token matches
        self.assertEqual(
            resolve_language_preference("pt-BR,pt-PT,pt,en-US", ["pt-PT", "pt-BR", "ja-JP"]),
            "pt-BR",
        )
        # Unmatched list returns empty string without error
        self.assertEqual(resolve_language_preference(pl_pref, ["de-DE", "fr-FR"]), "")


if __name__ == "__main__":
    unittest.main()
