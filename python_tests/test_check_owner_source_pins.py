# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise XML source-pin closure without loading Rails or Ruby guards."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from check_owner_source_pins import PinError, _map_body, check_source_pins  # noqa: E402

BASELINE_GUARDS = {
    f"lib/redmine/{name}_xml_owner_guard.rb"
    for name in (
        "document_categories",
        "document_detail",
        "issue_categories_index",
        "issue_category_detail",
        "issue_priorities",
        "issue_relation_detail",
        "issue_status",
        "news_detail",
        "project_detail",
        "project_documents_index",
        "project_files_index",
        "project_news_index",
        "project_versions_index",
        "project_wiki_index",
        "projects",
        "queries_index",
        "role_detail",
        "roles",
        "time_entry_activities",
        "tracker",
        "version_detail",
    )
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def guard(module: str, entries: list[tuple[str, str]], *, inherited: str | None = None, extra: str = "") -> str:
    body = ",\n".join(f"      '{path}' => '{value}'" for path, value in entries)
    assignment = (
        f"Redmine::{inherited}::SOURCE_SHA256.merge(\n{body}\n    ).freeze"
        if inherited
        else "{\n" + body + "\n    }.freeze"
    )
    return (
        "module Redmine\n"
        f"  module {module}\n"
        f"    SOURCE_SHA256 = {assignment}\n"
        f"{extra}"
        "  end\nend\n"
    )


@contextmanager
def fixture(files: dict[str, bytes | str], *, untracked: set[str] | None = None):
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        for name, contents in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents.encode() if isinstance(contents, str) else contents)
        subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
        for name in files:
            if name not in (untracked or set()):
                subprocess.run(["git", "-C", str(root), "add", "--", name], check=True, capture_output=True)
        yield root


class XmlSourcePinTest(unittest.TestCase):
    def test_real_tracked_guard_tree_has_stable_closure(self):
        first = check_source_pins(ROOT)
        self.assertEqual(first, check_source_pins(ROOT))
        self.assertGreaterEqual(first["guard_count"], len(BASELINE_GUARDS))
        self.assertGreater(first["literal_pin_count"], 300)
        self.assertTrue(BASELINE_GUARDS.issubset(first["closures"]))

    def test_valid_base_inherited_method_merge_and_alias(self):
        model = b"class Example; end\n"
        base = guard("BaseXmlOwnerGuard", [("app/model.rb", digest(model))])
        base_path = "lib/redmine/base_xml_owner_guard.rb"
        derived_path = "lib/redmine/derived_xml_owner_guard.rb"
        alias_path = "lib/redmine/alias_xml_owner_guard.rb"
        method_path = "lib/redmine/method_xml_owner_guard.rb"
        derived = guard("DerivedXmlOwnerGuard", [(base_path, digest(base.encode()))], inherited="BaseXmlOwnerGuard")
        alias = guard(
            "AliasXmlOwnerGuard",
            [(base_path, digest(base.encode()))],
            extra="    def self.current?\n      detail = Redmine::BaseXmlOwnerGuard\n      detail::SOURCE_SHA256\n    end\n",
        )
        method = guard(
            "MethodXmlOwnerGuard",
            [(base_path, digest(base.encode()))],
            extra="    def self.current?\n      Redmine::BaseXmlOwnerGuard::SOURCE_SHA256.merge(SOURCE_SHA256)\n    end\n",
        )
        with fixture({"app/model.rb": model, base_path: base, derived_path: derived, alias_path: alias, method_path: method}) as root:
            result = check_source_pins(root)
            self.assertEqual(4, result["guard_count"])
            self.assertIn("app/model.rb", result["closures"][derived_path])
            self.assertIn("app/model.rb", result["closures"][alias_path])
            self.assertIn("app/model.rb", result["closures"][method_path])

    def test_stale_pin_and_changed_source_fail(self):
        model = b"original"
        path = "lib/redmine/base_xml_owner_guard.rb"
        source = guard("BaseXmlOwnerGuard", [("app/model.rb", digest(model))])
        with fixture({"app/model.rb": model, path: source}) as root:
            (root / "app/model.rb").write_bytes(b"changed")
            with self.assertRaisesRegex(PinError, "stale source pin"):
                check_source_pins(root)

    def test_commented_base_terminator_cannot_hide_a_later_pin(self):
        first = b"first"
        second = b"second"
        path = "lib/redmine/base_xml_owner_guard.rb"
        source = guard(
            "BaseXmlOwnerGuard",
            [("app/first.rb", digest(first)), ("app/second.rb", digest(second))],
        ).replace("      'app/second.rb'", "      # }.freeze\n      'app/second.rb'")
        with fixture({"app/first.rb": first, "app/second.rb": second, path: source}) as root:
            self.assertIn("app/second.rb", check_source_pins(root)["closures"][path])
            (root / "app/second.rb").write_bytes(b"changed")
            with self.assertRaisesRegex(PinError, "stale source pin: app/second.rb"):
                check_source_pins(root)

    def test_commented_inherited_terminator_cannot_hide_a_later_pin(self):
        first = b"first"
        second = b"second"
        base_path = "lib/redmine/base_xml_owner_guard.rb"
        derived_path = "lib/redmine/derived_xml_owner_guard.rb"
        base = guard("BaseXmlOwnerGuard", [("app/first.rb", digest(first))])
        derived = guard(
            "DerivedXmlOwnerGuard",
            [(base_path, digest(base.encode())), ("app/second.rb", digest(second))],
            inherited="BaseXmlOwnerGuard",
        ).replace("      'app/second.rb'", "      # ).freeze\n      'app/second.rb'")
        with fixture({"app/first.rb": first, "app/second.rb": second, base_path: base, derived_path: derived}) as root:
            self.assertIn("app/second.rb", check_source_pins(root)["closures"][derived_path])
            (root / "app/second.rb").write_bytes(b"changed")
            with self.assertRaisesRegex(PinError, "stale source pin: app/second.rb"):
                check_source_pins(root)

    def test_quoted_terminator_is_not_a_map_end(self):
        tail = '{"quoted \\"}.freeze" # }.freeze\n}.freeze'
        self.assertEqual('"quoted \\"}.freeze" ', _map_body(tail, 1, "}", "example"))

    def test_chained_map_expression_cannot_hide_a_later_pin(self):
        first = b"first"
        second = b"second"
        base_path = "lib/redmine/base_xml_owner_guard.rb"
        derived_path = "lib/redmine/derived_xml_owner_guard.rb"
        base = guard("BaseXmlOwnerGuard", [("app/first.rb", digest(first))])
        continuations = (
            ".merge('app/second.rb' => '" + digest(second) + "')",
            "\n      .merge('app/second.rb' => '" + digest(second) + "')",
            " # comment\n      # another comment\n      .merge('app/second.rb' => '" + digest(second) + "')",
        )
        for inherited in (False, True):
            path = derived_path if inherited else base_path
            pins = [(base_path, digest(base.encode()))] if inherited else [("app/first.rb", digest(first))]
            source = guard(
                "DerivedXmlOwnerGuard" if inherited else "BaseXmlOwnerGuard",
                pins,
                inherited="BaseXmlOwnerGuard" if inherited else None,
            )
            terminator = ").freeze" if inherited else "}.freeze"
            for continuation in continuations:
                with self.subTest(inherited=inherited, continuation=continuation):
                    chained = source.replace(terminator, terminator + continuation, 1)
                    files = {"app/first.rb": first, "app/second.rb": second, path: chained}
                    if inherited:
                        files[base_path] = base
                    with fixture(files) as root:
                        with self.assertRaisesRegex(PinError, "continued SOURCE_SHA256 expression"):
                            check_source_pins(root)

    def test_inherited_map_requires_direct_defining_file_pin(self):
        model = b"example"
        base = guard("BaseXmlOwnerGuard", [("app/model.rb", digest(model))])
        derived = guard("DerivedXmlOwnerGuard", [("app/model.rb", digest(model))], inherited="BaseXmlOwnerGuard")
        with fixture({"app/model.rb": model, "lib/redmine/base_xml_owner_guard.rb": base, "lib/redmine/derived_xml_owner_guard.rb": derived}) as root:
            with self.assertRaisesRegex(PinError, "map-defining guard is not pinned"):
                check_source_pins(root)

    def test_cycle_is_reported_before_hash_mismatch(self):
        a = guard("AlphaXmlOwnerGuard", [("lib/redmine/beta_xml_owner_guard.rb", "0" * 64)], inherited="BetaXmlOwnerGuard")
        b = guard("BetaXmlOwnerGuard", [("lib/redmine/alpha_xml_owner_guard.rb", "0" * 64)], inherited="AlphaXmlOwnerGuard")
        with fixture({"lib/redmine/alpha_xml_owner_guard.rb": a, "lib/redmine/beta_xml_owner_guard.rb": b}) as root:
            with self.assertRaisesRegex(PinError, "cyclic XML guard"):
                check_source_pins(root)

    def test_duplicate_pin_and_unsupported_map_syntax_fail(self):
        model = b"example"
        source = guard("BaseXmlOwnerGuard", [("app/model.rb", digest(model))] * 2)
        with fixture({"app/model.rb": model, "lib/redmine/base_xml_owner_guard.rb": source}) as root:
            with self.assertRaisesRegex(PinError, "duplicate SOURCE_SHA256 path"):
                check_source_pins(root)
        conflict = guard("BaseXmlOwnerGuard", [("app/model.rb", digest(model)), ("app/model.rb", "0" * 64)])
        with fixture({"app/model.rb": model, "lib/redmine/base_xml_owner_guard.rb": conflict}) as root:
            with self.assertRaisesRegex(PinError, "duplicate SOURCE_SHA256 path"):
                check_source_pins(root)
        unsupported = "module Redmine\n  module BaseXmlOwnerGuard\n    SOURCE_SHA256 = Hash.new\n  end\nend\n"
        with fixture({"lib/redmine/base_xml_owner_guard.rb": unsupported}) as root:
            with self.assertRaisesRegex(PinError, "unsupported SOURCE_SHA256 assignment"):
                check_source_pins(root)

    def test_missing_untracked_and_symlink_sources_fail(self):
        model = b"example"
        source = guard("BaseXmlOwnerGuard", [("app/model.rb", digest(model))])
        path = "lib/redmine/base_xml_owner_guard.rb"
        with fixture({"app/model.rb": model, path: source}, untracked={"app/model.rb"}) as root:
            with self.assertRaisesRegex(PinError, "untracked or noncanonical"):
                check_source_pins(root)
        with fixture({path: source}) as root:
            with self.assertRaisesRegex(PinError, "untracked or noncanonical"):
                check_source_pins(root)
        traversing = guard("BaseXmlOwnerGuard", [("../app/model.rb", digest(model))])
        with fixture({"app/model.rb": model, path: traversing}) as root:
            with self.assertRaisesRegex(PinError, "untracked or noncanonical"):
                check_source_pins(root)
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as target_directory:
            root = Path(temporary)
            (root / "app").mkdir()
            (root / "lib/redmine").mkdir(parents=True)
            outside = Path(target_directory) / "model.rb"
            outside.write_bytes(model)
            (root / "app/model.rb").symlink_to(outside)
            (root / path).write_text(source)
            subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "add", "."], check=True, capture_output=True)
            with self.assertRaisesRegex(PinError, "symlink"):
                check_source_pins(root)

    def test_gem_map_is_not_compared_with_rails_root(self):
        model = b"example"
        base = guard("BaseXmlOwnerGuard", [("app/model.rb", digest(model))])
        base = base.replace(
            "  end\nend\n",
            "    GEM_SOURCE_SHA256 = {['gem', '1', 'lib/gem.rb'] => '" + "0" * 64 + "'}.freeze\n  end\nend\n",
        )
        with fixture({"app/model.rb": model, "lib/redmine/base_xml_owner_guard.rb": base}) as root:
            self.assertEqual(1, check_source_pins(root)["guard_count"])

    def test_unresolved_alias_is_rejected(self):
        model = b"example"
        base = guard(
            "BaseXmlOwnerGuard",
            [("app/model.rb", digest(model))],
            extra="    def self.current?\n      detail::SOURCE_SHA256\n    end\n",
        )
        with fixture({"app/model.rb": model, "lib/redmine/base_xml_owner_guard.rb": base}) as root:
            with self.assertRaisesRegex(PinError, "unresolved source-map alias"):
                check_source_pins(root)

    def test_reassigned_or_ambiguous_alias_is_rejected(self):
        model = b"example"
        alpha_path = "lib/redmine/alpha_xml_owner_guard.rb"
        beta_path = "lib/redmine/beta_xml_owner_guard.rb"
        gamma_path = "lib/redmine/gamma_xml_owner_guard.rb"
        alpha = guard("AlphaXmlOwnerGuard", [("app/model.rb", digest(model))])
        beta = guard("BetaXmlOwnerGuard", [("app/model.rb", digest(model))])
        cases = (
            (
                "dynamic reassignment",
                "      detail = Redmine::AlphaXmlOwnerGuard\n"
                "      detail = Redmine.const_get('BetaXmlOwnerGuard')\n",
            ),
            (
                "conditional binding",
                "      detail = Redmine::AlphaXmlOwnerGuard if condition\n",
            ),
            (
                "method parameter",
                "      detail = Redmine::AlphaXmlOwnerGuard\n"
                "      def current?(detail)\n      end\n",
            ),
            (
                "interpolated reassignment",
                "      detail = Redmine::AlphaXmlOwnerGuard\n"
                '      "#{detail = Redmine::BetaXmlOwnerGuard}"\n',
            ),
        )
        for name, prefix in cases:
            with self.subTest(name=name):
                gamma = guard(
                    "GammaXmlOwnerGuard",
                    [(alpha_path, digest(alpha.encode()))],
                    extra="    def self.check\n" + prefix + "      detail::SOURCE_SHA256\n    end\n",
                )
                with fixture(
                    {"app/model.rb": model, alpha_path: alpha, beta_path: beta, gamma_path: gamma}
                ) as root:
                    with self.assertRaisesRegex(PinError, "source-map alias"):
                        check_source_pins(root)

    def test_unsupported_source_map_reference_is_rejected(self):
        model = b"example"
        alpha_path = "lib/redmine/alpha_xml_owner_guard.rb"
        beta_path = "lib/redmine/beta_xml_owner_guard.rb"
        alpha = guard("AlphaXmlOwnerGuard", [("app/model.rb", digest(model))])
        references = (
            "Redmine::AlphaXmlOwnerGuard:: SOURCE_SHA256",
            "Redmine::AlphaXmlOwnerGuard::\n        SOURCE_SHA256",
            "Redmine::AlphaXmlOwnerGuard.const_get(:SOURCE_SHA256)",
            "detail = Redmine::AlphaXmlOwnerGuard\n      detail:: SOURCE_SHA256",
            '"#{Redmine::AlphaXmlOwnerGuard::SOURCE_SHA256}"',
            "# Redmine::AlphaXmlOwnerGuard::SOURCE_SHA256",
        )
        for reference in references:
            with self.subTest(reference=reference):
                beta = guard(
                    "BetaXmlOwnerGuard",
                    [("app/model.rb", digest(model))],
                    extra="    def self.check\n      " + reference + "\n    end\n",
                )
                with fixture({"app/model.rb": model, alpha_path: alpha, beta_path: beta}) as root:
                    with self.assertRaisesRegex(PinError, "unsupported source-map reference"):
                        check_source_pins(root)


if __name__ == "__main__":
    unittest.main()
