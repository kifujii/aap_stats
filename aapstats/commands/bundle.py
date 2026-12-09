"""aapstats bundle: 移行元で、gitlab-config と aap-config を組み立てる（R13-3、R13-4）。

AAP にも GitLab にも接続しない。組み立てのしかたは bundle.py を参照。
"""

import logging

from ..bundle import build

log = logging.getLogger("aapstats")


def run(client, args, renderer):
    m = build(
        args.export,
        args.gitlab,
        args.output_dir,
        args.env,
        target_gitlab=args.target_gitlab_url,
        target_aap=args.target_aap_url,
        force=args.force,
    )
    rows = []
    gl = m["made"].get("gitlab-config")
    if gl:
        rows.append({"item": "gitlab-config", "value": f"定義 {len(gl['definitions'])} ファイル、プロジェクトのファイル {gl['imports']} 件、デプロイトークンを作るグループ: {', '.join(gl['deploy_token_groups']) or 'なし'}"})
    aap = m["made"].get("aap-config")
    if aap:
        rows.append({"item": "aap-config", "value": f"定義 {len(aap['objects'])} ファイル、置き換える URL {aap['scm_urls']} 件"})
    if renderer.fmt != "table":
        sections = [("made", "", rows, ["item", "value"]), ("todo", "", [{"message": t} for t in m["todo"]], ["message"])]
        renderer.document(sections)
    else:
        # 表の形だと長い文が切れるため、行ごとに書く
        out = renderer.out
        out.write(f"■ 組み立てたもの（{args.output_dir}）\n")
        for r in rows:
            out.write(f"  {r['item']}: {r['value']}\n")
        if m["todo"]:
            out.write(f"\n■ 移行先で確かめること・書き込むこと（{len(m['todo'])} 件。手順は docs/migration-runbook.md）\n")
            for i, t in enumerate(m["todo"], 1):
                out.write(f"  {i}. {t}\n")
    log.info("組み立てました: %s（記録と、確かめることの一覧は manifest.yml）", args.output_dir)
    return 0


def add_arguments(parser):
    parser.add_argument("--export", metavar="DIR", help="aapstats export の書き出し先")
    parser.add_argument("--gitlab", metavar="DIR", help="aapstats gitlab-export の書き出し先")
    parser.add_argument("--output-dir", required=True, metavar="DIR", help="組み立てる先のディレクトリ（空か、まだないもの）")
    parser.add_argument("--env", default="target", metavar="NAME", help="移行先の環境名。env/<環境名>/ に設定を置く（既定: target）")
    parser.add_argument("--target-gitlab-url", metavar="URL", help="移行先の GitLab の URL。AAP のプロジェクトが読むリポジトリの URL を、この URL に置き換える")
    parser.add_argument("--target-aap-url", metavar="URL", help="移行先の AAP の URL")
    parser.add_argument("--force", action="store_true", help="出力先が空でなくても作り直す")
