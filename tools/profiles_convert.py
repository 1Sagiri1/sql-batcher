"""YAML <-> JSON 连接配置双向转换工具。

用法示例:
  导出 YAML 为 JSON:
    python tools/profiles_convert.py export-json --yaml profiles.yaml --out profiles.json
  导入 JSON 转为 YAML:
    python tools/profiles_convert.py import-json --json profiles.json --out profiles.yaml
"""

import argparse
import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.profiles import dump_profiles_yaml, normalize_profile, parse_yaml_profiles


def export_yaml_to_json(yaml_path, out_path):
    text = Path(yaml_path).read_text(encoding="utf-8")
    profiles = parse_yaml_profiles(text)
    Path(out_path).write_text(json.dumps(profiles, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(profiles)


def import_json_to_yaml(json_path, out_path):
    raw = json.loads(Path(json_path).read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "profiles" in raw:
        items = raw["profiles"]
    elif isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        items = [raw]
    else:
        raise ValueError("JSON 格式必须是数组或包含 profiles 的对象")
    normalized = [normalize_profile(item, idx) for idx, item in enumerate(items, start=1)]
    yaml_text = dump_profiles_yaml(normalized)
    Path(out_path).write_text(yaml_text, encoding="utf-8")
    return len(normalized)


def main():
    parser = argparse.ArgumentParser(description="YAML 与 JSON 连接配置双向转换工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_exp = sub.add_parser("export-json", help="将 YAML 配置导出为 JSON")
    p_exp.add_argument("--yaml", default="profiles.yaml", help="输入 YAML 文件路径")
    p_exp.add_argument("--out", default="profiles.json", help="输出 JSON 文件路径")

    p_imp = sub.add_parser("import-json", help="将 JSON 配置导入并转换为 YAML")
    p_imp.add_argument("--json", required=True, help="输入 JSON 文件路径")
    p_imp.add_argument("--out", default="profiles.yaml", help="输出 YAML 文件路径")

    args = parser.parse_args()
    if args.command == "export-json":
        count = export_yaml_to_json(args.yaml, args.out)
        print(f"已导出 {count} 条配置到 {args.out}")
    elif args.command == "import-json":
        count = import_json_to_yaml(args.json, args.out)
        print(f"已转换 {count} 条配置到 {args.out}")


if __name__ == "__main__":
    main()
