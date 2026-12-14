"""aapstats export: 移行対象を YAML に書き出す（R11-2、R14）。

plan と同じ確認を行い、問題がなければ、移行するリソースを ansible.controller / ansible.platform の
モジュールの引数の形の YAML に書き出す。問題があれば何も書き出さず、終了コード 3 で終わる。
書き出すファイルの一覧は export.py を参照。
"""

import logging
import os

from ..decisions import read_sheets
from ..errors import EXIT_DECISIONS, EXIT_OK, ConfigError
from ..export import FILES, Exporter, build_manifest, write
from ..plan import compute
from ..report import TYPE_LABEL
from .plan import MODIFICATION_COLUMNS, PROBLEM_COLUMNS, SUMMARY_COLUMNS, build_rows, modification_rows, yes_no

log = logging.getLogger("aapstats")


def run(client, args, renderer):
    outdir = args.output_dir
    if os.path.exists(outdir) and os.listdir(outdir) and not args.force:
        raise ConfigError(f"書き出し先 {outdir} は空ではありません。別のディレクトリを指定するか、上書きするときは --force を付けてください")

    sheet = read_sheets(args.decisions, TYPE_LABEL)
    plan = compute(client, sheet, client.settings.unused_days, modifications=args.modifications, allow_custom_roles=args.allow_custom_roles)
    summary, problems, resources, skipped = build_rows(plan)
    mods = modification_rows(plan)

    if plan.errors:
        renderer.document(
            [
                ("summary", "■ サマリー", summary, SUMMARY_COLUMNS),
                ("problems", f"■ 問題（エラー {len(plan.errors)} 件）", problems, PROBLEM_COLUMNS),
            ]
        )
        log.error("判断シートか修正シートに問題が %d 件あるため、書き出しませんでした。plan で問題を確かめて直してください", len(plan.errors))
        return EXIT_DECISIONS

    exporter = Exporter(client, plan, inventory_instance_groups=not args.no_inventory_instance_groups)
    data = exporter.build()
    manifest = build_manifest(client, plan, summary, args.decisions, args.modifications, mods)
    if plan.modifications is not None:
        manifest["new_organizations"] = list(plan.modifications.new_orgs)
    if args.no_inventory_instance_groups:
        manifest["removed_inventory_instance_groups"] = exporter.removed_inventory_instance_groups
    write(outdir, data, exporter, manifest)

    rows = [{"file": fname, "variable": var, "module": module or "（適用時に ID を引く）", "count": len(data[var])} for fname, var, module in FILES]
    rows += [
        {"file": "vault_template.yml", "variable": "vault_credentials / vault_authenticators", "module": "（秘密の値のひな形）", "count": sum(len(v) for v in exporter.vault["vault_credentials"].values()) + sum(len(v) for v in exporter.vault["vault_authenticators"].values())},
        {"file": "mapping_values.yml", "variable": "scm_urls / execution_environment_images / instance_groups", "module": "（置き換えの対応表の材料）", "count": sum(len(v) for v in exporter.mapping.values())},
        {"file": "manifest.yml", "variable": "", "module": "（判断の記録）", "count": len(manifest["decisions"])},
    ]
    sections = [("files", f"■ 書き出したファイル（{outdir}）", rows, ["file", "variable", "module", "count"])]
    if mods:
        sections.append(("modifications", f"■ 当てた修正（{len(mods)} 件。manifest.yml に記録）", yes_no(mods), MODIFICATION_COLUMNS))
    if exporter.warnings:
        sections.append(("warnings", f"■ 確かめてほしいこと（{len(exporter.warnings)} 件）", [{"message": w} for w in exporter.warnings], ["message"]))
    if problems:
        sections.append(("problems", "■ plan の警告", problems, PROBLEM_COLUMNS))
    renderer.document(sections)
    log.info("書き出しました: %s（ファイルの権限は 600）。秘密の値は vault_template.yml を元に Vault で入れてください", outdir)
    return EXIT_OK


def add_arguments(parser):
    parser.add_argument(
        "--allow-custom-roles",
        action="store_true",
        help="チームのロールで使うカスタムロールを、移行先で同じ名前で作ったときに付ける。カスタムロールのエラーを警告にする（カスタムロールは移行しない）",
    )
    parser.add_argument("--decisions", action="append", required=True, metavar="CSV", help="判断を書き込んだ判断シート（複数指定可）")
    parser.add_argument(
        "--modifications",
        action="append",
        metavar="CSV",
        help="移行するときに名前・組織・設定を直す修正シート（複数指定可）。plan で確かめたものと同じものを指定する",
    )
    parser.add_argument("--output-dir", required=True, metavar="DIR", help="書き出し先のディレクトリ（空か、まだないもの）")
    parser.add_argument(
        "--no-inventory-instance-groups",
        action="store_true",
        help="インベントリのインスタンスグループと「組織のインスタンスグループを使わない」の設定を書き出さない（移行先でインスタンスグループの構成が変わるとき）",
    )
    parser.add_argument("--force", action="store_true", help="書き出し先が空でなくても上書きする")
