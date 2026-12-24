"""Connect the CRM editor to the existing, deployment-preserved landing HTML."""
from datetime import datetime
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile

EDITOR_TAGS = """  <link rel="stylesheet" href="landing-editor.css?v=9">
  <script src="landing-content.js?v=17" defer></script>
  <style id="landing-glow-initial">
    :root:not([data-landing-content-ready]) :is(.ambient--lime, .ambient--ring, .stage-ring) {
      visibility: hidden;
    }
  </style>
"""
STOCK_FAVICON_TAGS = (
    '<link rel="icon" href="assets/favicon.ico?v=stock-1" sizes="any">\n'
    '  <link rel="icon" type="image/png" sizes="32x32" href="assets/favicon-32x32.png?v=stock-1">'
)


def connect_editor(markup):
    markup = markup.replace(
        '<link rel="icon" type="image/png" href="/landing-logo.png?v=tab-2">',
        STOCK_FAVICON_TAGS,
        1,
    )
    # The published HTML is preserved during deployment, so update its login
    # target when reconnecting the editor on the new domain.
    markup = markup.replace(
        'var crmUrl = "https://lk-crm.akvilon.tech/login";',
        'var crmUrl = /^(?:www\\.)?crm-peredacha\\.ru$/.test(location.hostname)'
        ' ? "https://lk.crm-peredacha.ru/login" : "https://lk-crm.akvilon.tech/login";',
    )
    if EDITOR_TAGS in markup:
        return markup
    old_tags = re.compile(
        r'  <link rel="stylesheet" href="landing-editor\.css\?v=\d+">\s*'
        r'<script src="landing-content\.js\?v=\d+" defer></script>\s*'
        r'(?:<style id="landing-glow-initial">[^<]*</style>\s*)?'
    )
    if len(old_tags.findall(markup)) == 1:
        return old_tags.sub(EDITOR_TAGS, markup, count=1)
    if "landing-content.js" in markup or "landing-editor.css" in markup:
        raise ValueError("В HTML уже есть другая версия подключения редактора.")
    updated, count = re.subn(r"</head>", lambda match: EDITOR_TAGS + match[0], markup, count=1, flags=re.IGNORECASE)
    if not count:
        raise ValueError("В HTML лендинга отсутствует закрывающий тег head.")
    return updated


def main():
    root = Path(__file__).resolve().parents[1]
    index = root / "landing/index.html"
    if index.is_symlink() or not index.is_file():
        raise SystemExit(f"Ожидался обычный файл {index}")
    with index.open(encoding="utf-8", newline="") as source:
        original = source.read()
    updated = connect_editor(original)
    if updated == original:
        print("Редактор уже подключён.")
        return
    backups = Path.home() / ".local/state/peredacha/landing"
    backups.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = backups / f"index-{datetime.now():%Y%m%d-%H%M%S-%f}.html"
    shutil.copy2(index, backup)
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=index.parent, delete=False) as pending:
        temporary_path = Path(pending.name)
        try:
            pending.write(updated)
            pending.close()
            shutil.copystat(index, temporary_path)
            temporary_path.replace(index)
        finally:
            temporary_path.unlink(missing_ok=True)
    print(f"Редактор подключён. Предыдущий HTML сохранён в {backup}")


if __name__ == "__main__":
    main()
