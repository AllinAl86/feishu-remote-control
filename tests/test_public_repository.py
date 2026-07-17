from __future__ import annotations

import unittest
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


class PublicRepositoryTests(unittest.TestCase):
    def test_example_environment_uses_only_placeholders(self) -> None:
        example = (REPOSITORY_ROOT / ".env.example").read_text(encoding="utf-8")

        self.assertIn("FEISHU_APP_ID=your_app_id_here", example)
        self.assertIn("FEISHU_APP_SECRET=your_app_secret_here", example)
        self.assertIn("FEISHU_USER_OPEN_ID=your_user_open_id_here", example)
        self.assertNotIn("sk-", example)

    def test_public_maintenance_documents_exist(self) -> None:
        for relative_path in ("LICENSE", "CHANGELOG.md", "SECURITY.md", "docs/CODEX_FOR_OSS.md"):
            with self.subTest(relative_path=relative_path):
                self.assertTrue((REPOSITORY_ROOT / relative_path).is_file())


if __name__ == "__main__":
    unittest.main()
