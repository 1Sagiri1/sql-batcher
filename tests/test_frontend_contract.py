import re
import shutil
import subprocess
import unittest
from pathlib import Path

from src.bridge_server import BASE_DIR, STATIC_FILES

FRONTEND_DIR = BASE_DIR / "frontend"
INDEX_HTML = FRONTEND_DIR / "index.html"
APP_JS = FRONTEND_DIR / "app.js"

# Dynamically created at runtime by showToast()
DYNAMIC_DOM_IDS = {"toastContainer"}

# Unambiguous _Avoid_ terms from GLOSSARY.md that must not appear in static UI copy
BANNED_GLOSSARY_TERMS = (
    "选中列",
    "查询列",
    "备选文件",
    "执行记录",
    "错误批次",
    "导出文件",
    "合并文件",
    "临时文件",
)


class FrontendContractTests(unittest.TestCase):
    def setUp(self):
        self.html = INDEX_HTML.read_text(encoding="utf-8")
        self.js = APP_JS.read_text(encoding="utf-8")

    def test_dom_ids_referenced_in_js_exist_in_html(self):
        defined_ids = set(re.findall(r'\bid="([^"]+)"', self.html))
        referenced_ids = {
            match
            for match in re.findall(r'document\.getElementById\("([^"]+)"\)', self.js)
            if match not in DYNAMIC_DOM_IDS
        }
        missing = sorted(referenced_ids - defined_ids)
        self.assertEqual(missing, [], f"app.js references DOM IDs missing in index.html: {missing}")

    def test_local_assets_in_html_are_registered_in_bridge_server(self):
        asset_refs = re.findall(r'\b(?:href|src)="(\./[^"]+)"', self.html)
        self.assertTrue(asset_refs, "Expected local asset references in frontend/index.html")
        for ref in asset_refs:
            route = "/" + ref[2:]
            self.assertIn(
                route,
                STATIC_FILES,
                f"Local asset {ref} in frontend/index.html is not registered in bridge_server.STATIC_FILES",
            )
            target = (BASE_DIR / STATIC_FILES[route]).resolve()
            self.assertTrue(target.is_file(), f"Registered static asset missing on disk: {target}")

    def test_app_js_syntax_valid(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed in PATH")
        proc = subprocess.run(
            [node, "--check", str(APP_JS)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"node --check failed:\n{proc.stderr}")

    def test_static_html_uses_glossary_terms(self):
        found = [term for term in BANNED_GLOSSARY_TERMS if term in self.html]
        self.assertEqual(found, [], f"Banned GLOSSARY.md terms found in frontend/index.html: {found}")


if __name__ == "__main__":
    unittest.main()
