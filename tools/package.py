"""Build the uploadable AstrBot plugin from an explicit source list."""
import ast
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
NAME = "astrbot_plugin_alice_call"
FILES = ("_conf_schema.json", "audio.py", "bridge.py", "dialog.py", "main.py",
         "metadata.yaml", "quality.py", "speech.py")


def main():
    source = ROOT / NAME
    files = {}
    for filename in FILES:
        path = source / filename
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Expected a regular file: {filename}")
        content = path.read_bytes()
        if filename.endswith(".py"):
            ast.parse(content, filename)
        elif filename.endswith(".json"):
            json.loads(content)
        files[filename] = content
    target = ROOT / "dist" / f"{NAME}.zip"
    target.parent.mkdir(exist_ok=True)
    with ZipFile(target, "w") as z:
        for filename, content in files.items():
            meta = ZipInfo(filename)
            meta.external_attr = 0o100644 << 16
            z.writestr(meta, content, compress_type=ZIP_DEFLATED)
    with ZipFile(target) as z:
        assert z.testzip() is None and z.namelist() == list(FILES)
    print(target)


if __name__ == "__main__":
    main()
