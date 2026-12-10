"""The wheel of the platform-ontology, the lock and the version in text (barte-ai-services/.github#129, parent #128).

The unit tests of ontology_wheels.py: no git, no registry, no uv. The same behaviour through the commands and the
patch is in ontology_pin_bump_test.py.

    python3 -m unittest discover -s .github/scripts -p ontology_wheels_test.py -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ontology_conformance as oc  # noqa: E402  (after the path insert)
import ontology_wheels as ow  # noqa: E402

OLD_VERSION, NEW_VERSION = "0.4.0", "0.5.0"
VERSIONS = ow.Versions(OLD_VERSION, NEW_VERSION)
OLD_WHEEL = f"platform_ontology-{OLD_VERSION}-py3-none-any.whl"
NEW_WHEEL = f"platform_ontology-{NEW_VERSION}-py3-none-any.whl"
LOCK = (
    'version = 1\n\n[[package]]\nname = "guild"\nversion = "0.0.0"\nsource = { virtual = "." }\n\n'
    f'[[package]]\nname = "platform-ontology"\nversion = "0.4.0"\nsource = {{ path = ".ontology/wheels/{OLD_WHEEL}" }}\nwheels = [\n]\n\n'
    '[[package]]\nname = "other"\nversion = "1.0"\nsource = { path = "vendor/other-1.0-py3-none-any.whl" }\n'
)


def lock_targets(files: dict[str, str]) -> list[ow.LockTarget]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        return ow.lock_targets(root, sorted(files))


class VersionInText(unittest.TestCase):
    def test_the_names_of_the_ontology_are_the_only_anchors(self) -> None:
        """#129/AC-3"""
        cases = {
            "platform-ontology==0.4.0": "platform-ontology==0.5.0",
            "platform_ontology == 0.4.0": "platform_ontology == 0.5.0",
            "platform_ontology-0.4.0-py3-none-any.whl": "platform_ontology-0.5.0-py3-none-any.whl",
            "platform-ontology-0.4.0.tar.gz": "platform-ontology-0.5.0.tar.gz",
            "ghcr.io/barte-ai-services/platform-ontology:0.4.0": "ghcr.io/barte-ai-services/platform-ontology:0.5.0",
            "git clone -b v0.4.0 git@github.com:barte-ai-services/platform-ontology.git": "git clone -b v0.5.0 git@github.com:barte-ai-services/platform-ontology.git",
            "git clone \\\n  --branch v0.4.0 \\\n  https://github.com/barte-ai-services/platform-ontology.git": "git clone \\\n  --branch v0.5.0 \\\n  https://github.com/barte-ai-services/platform-ontology.git",
            "pip install git+https://github.com/barte-ai-services/platform-ontology.git@v0.4.0": "pip install git+https://github.com/barte-ai-services/platform-ontology.git@v0.5.0",
            "https://github.com/barte-ai-services/platform-ontology/releases/tag/v0.4.0": "https://github.com/barte-ai-services/platform-ontology/releases/tag/v0.5.0",
            '[[package]]\nname = "platform-ontology"\nversion = "0.4.0"\n': '[[package]]\nname = "platform-ontology"\nversion = "0.5.0"\n',
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(ow.rewrite_versions(text, VERSIONS), expected)
        for text in (
            "other-lib==0.4.0",
            "other_lib-0.4.0-py3-none-any.whl",
            "my-platform-ontology==0.4.0",
            "platform-ontology-reader==0.4.0",
            "platform-ontology==0.4.0.1",
            "platform-ontology==0.4.01",
            "platform-ontology==0.4.0rc1",
            "platform-ontology==10.4.0",
            "platform-ontology release v0.4.0 notes",
            "git clone --branch v0.4.0 https://github.com/o/other-tool.git",
            "postgres:0.4.0",
            '[[package]]\nname = "other"\nversion = "0.4.0"\n',
            '[[package]]\nname = "platform-ontology-reader"\nversion = "0.4.0"\n',
        ):
            with self.subTest(unchanged=text):
                self.assertEqual(ow.rewrite_versions(text, VERSIONS), text)


class ReplacementRule(unittest.TestCase):
    def test_the_rule_in_isolation(self) -> None:
        """#129/AC-4"""
        deleted = [f".wheels/{OLD_WHEEL}", "docs/a.md"]
        cases = {
            "replacement": ({f".wheels/{NEW_WHEEL}": "100644"}, {f".wheels/{NEW_WHEEL}"}),
            "none deleted there": ({f"x/{NEW_WHEEL}": "100644"}, set()),
            "executable": ({f".wheels/{NEW_WHEEL}": "100755"}, set()),
            "not a wheel": ({".wheels/other.whl": "100644", ".wheels/a.txt": "100644"}, set()),
            "of another package": ({".wheels/other-1.0-py3-none-any.whl": "100644"}, set()),
            "two for one": ({f".wheels/{NEW_WHEEL}": "100644", ".wheels/platform_ontology-0.5.0-py3-none-musl.whl": "100644"}, set()),
        }
        for label, (created, allowed) in cases.items():
            with self.subTest(case=label):
                self.assertEqual(ow.allowed_replacements(created, deleted), allowed)


class WheelNames(unittest.TestCase):
    def test_a_wheel_of_the_ontology_is_told_by_its_name_and_its_version(self) -> None:
        """#129/AC-2"""
        self.assertEqual(ow.wheel_parts(OLD_WHEEL, OLD_VERSION), "py3-none-any")
        self.assertIsNone(ow.wheel_parts(OLD_WHEEL, NEW_VERSION))
        self.assertIsNone(ow.wheel_parts("other-0.4.0-py3-none-any.whl", OLD_VERSION))
        self.assertEqual(ow.tracked_wheels([f".wheels/{OLD_WHEEL}", f".wheels/{NEW_WHEEL}", "a.txt"], OLD_VERSION), [f".wheels/{OLD_WHEEL}"])

    def test_the_image_wheel_with_the_tags_of_the_old_one_wins_and_a_missing_or_ambiguous_one_is_refused(self) -> None:
        """#129/AC-2"""
        with tempfile.TemporaryDirectory() as tmp:
            wheels = Path(tmp)
            with self.assertRaises(oc.InputError):
                ow.image_wheel(wheels, NEW_VERSION)
            (wheels / NEW_WHEEL).write_bytes(b"a")
            self.assertEqual(ow.image_wheel(wheels, NEW_VERSION), wheels / NEW_WHEEL)
            (wheels / f"platform_ontology-{NEW_VERSION}-py3-none-musl.whl").write_bytes(b"b")
            self.assertEqual(ow.image_wheel(wheels, NEW_VERSION, "py3-none-any"), wheels / NEW_WHEEL)
            with self.assertRaises(oc.InputError):
                ow.image_wheel(wheels, NEW_VERSION)
            with self.assertRaises(oc.InputError):
                ow.image_wheel(wheels, "0.9.0")


class LockTargets(unittest.TestCase):
    def test_a_lock_that_names_the_ontology_wheel_by_path_is_a_target_and_other_packages_are_not(self) -> None:
        """#129/AC-1: a workspace member's lock is read from its own folder"""
        found = lock_targets({"uv.lock": LOCK, "tools/x/uv.lock": LOCK})
        self.assertEqual(found, [ow.LockTarget("tools/x/uv.lock", f"tools/x/.ontology/wheels/{OLD_WHEEL}"), ow.LockTarget("uv.lock", f".ontology/wheels/{OLD_WHEEL}")])

    def test_a_lock_that_does_not_name_the_ontology_by_path_is_not_a_target(self) -> None:
        """#129/AC-5 and AC-1"""
        registry = LOCK.replace('source = { path = ".ontology/wheels/' + OLD_WHEEL + '" }', 'source = { registry = "https://pypi.org/simple" }')
        self.assertEqual(lock_targets({"uv.lock": registry}), [])
        self.assertEqual(lock_targets({"README.md": LOCK}), [])
        self.assertEqual(lock_targets({}), [])

    def test_a_path_that_leaves_the_checkout_is_refused(self) -> None:
        """#129/AC-1: the lock is the caller's data"""
        self.assertEqual(lock_targets({"uv.lock": LOCK}), [ow.LockTarget("uv.lock", f".ontology/wheels/{OLD_WHEEL}")])
        for path in ("../outside.whl", "/etc/outside.whl", ".git/hooks/x.whl"):
            with self.subTest(path=path), self.assertRaises(oc.InputError):
                lock_targets({"uv.lock": LOCK.replace(f".ontology/wheels/{OLD_WHEEL}", path)})


if __name__ == "__main__":
    unittest.main()
