"""文档里的相对链接与应用清单必须指向仓库里真实存在的东西。

两处都出过事：README 与架构文档引用过已删除的 `ipam/`、`tools/`、
`ai-assistant-design.md`、`topology-preview.png`，架构文档还长期写着
「保留两个 Django 应用」而 INSTALLED_APPS 有十几个。文档飘了没人发现，
是因为没有任何检查会因此变红。
"""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


PROJECT_ROOT = Path(__file__).resolve().parents[2]
MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)")
SKIPPED_SCHEMES = ("http://", "https://", "mailto:", "#")
# 只数本项目应用：Django 自带与第三方依赖不写进架构文档的应用清单。
THIRD_PARTY_APPS = {"rest_framework"}


def document_files():
    return [PROJECT_ROOT / "README.md", *(PROJECT_ROOT / "docs").rglob("*.md")]


def project_apps():
    names = set()
    for entry in settings.INSTALLED_APPS:
        top = entry.split(".")[0]
        # "django.contrib.auth" 的 top 是 "django"，别用 startswith("django.")。
        if top == "django" or top in THIRD_PARTY_APPS:
            continue
        names.add(top)
    return names


class DocumentLinkTests(SimpleTestCase):
    def test_relative_links_resolve(self):
        broken = []
        for path in document_files():
            text = path.read_text(encoding="utf-8")
            for match in MARKDOWN_LINK.finditer(text):
                target = match.group(1)
                if target.startswith(SKIPPED_SCHEMES):
                    continue
                relative = target.split("#")[0]
                if not relative:
                    continue
                if not (path.parent / relative).resolve().exists():
                    broken.append("%s -> %s" % (path.relative_to(PROJECT_ROOT), target))
        self.assertEqual(broken, [], "以下文档链接指向不存在的路径：\n" + "\n".join(broken))

    def test_scan_actually_reads_documents(self):
        """链接检查自己也要有下限：扫描文件数为零时上面那条断言恒成立。"""
        self.assertGreater(len(document_files()), 10)


class ArchitectureAppListTests(SimpleTestCase):
    def test_architecture_doc_lists_every_installed_app(self):
        text = (PROJECT_ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
        missing = sorted(app for app in project_apps() if "`%s`" % app not in text)
        self.assertEqual(
            missing, [],
            "docs/architecture.md 没有提到这些已安装的应用：" + ", ".join(missing),
        )

    def test_architecture_doc_app_count_matches(self):
        """文档里的「N 个项目应用」要和 INSTALLED_APPS 一致，加应用必须顺手改文档。"""
        text = (PROJECT_ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
        apps = project_apps()
        self.assertIn(
            "%d 个本项目应用" % len(apps), text,
            "docs/architecture.md 应写明「%d 个本项目应用」，实际应用集合：%s"
            % (len(apps), ", ".join(sorted(apps))),
        )
