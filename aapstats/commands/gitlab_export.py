"""aapstats gitlab-export: 移行元の GitLab を書き出す（R16、R18、R21-1）。

AAP には接続しない。プロファイルの gitlab_url と gitlab_token_file（管理者のトークン）を使う。
書き出すファイルは gitlab.py を参照。
"""

import logging
import os

from ..errors import ConfigError
from ..gitlab import GitLabClient, projects_from_aap_export, run_export

log = logging.getLogger("aapstats")


def run(client, args, renderer):
    settings = client.settings if client else args._settings
    outdir = args.output_dir
    if os.path.exists(outdir) and os.listdir(outdir) and not args.force:
        raise ConfigError(f"書き出し先 {outdir} は空ではありません。別のディレクトリを指定するか、上書きするときは --force を付けてください")
    if not (args.all or args.project or args.aap_export):
        raise ConfigError("対象のプロジェクトを指定してください: --all、--project、--aap-export のいずれか（組み合わせ可）")

    gl = GitLabClient(settings.gitlab_url, settings.gitlab_token, verify=settings.verify, timeout=settings.timeout)

    selection = None
    if not args.all:
        selection, seen = [], set()
        if args.aap_export:
            paths, others = projects_from_aap_export(args.aap_export, gl.url)
            for u in others:
                log.warning("AAP のプロジェクトが使うリポジトリのうち、この GitLab 以外のものは対象にしません: %s", u)
            for p in paths:
                if p not in seen:
                    selection.append((p, "AAP のプロジェクトが使う"))
                    seen.add(p)
        for p in args.project or []:
            p = p.strip("/")
            if p not in seen:
                selection.append((p, "指定"))
                seen.add(p)

    manifest = run_export(gl, outdir, selection, mode=args.mode, export_timeout=args.export_timeout)

    rows = [{"path": r["path"], "reason": r["reason"], "export": r.get("export", "―"), "bundle": r.get("bundle", "―")} for r in manifest["projects"]]
    counts = manifest["counts"]
    sections = [
        ("counts", f"■ 書き出した定義（{outdir}）", [{"item": k, "value": v} for k, v in counts.items()], ["item", "value"]),
        ("projects", "■ プロジェクト", rows, ["path", "reason", "export", "bundle"]),
    ]
    if manifest["warnings"]:
        sections.append(("warnings", f"■ 確かめてほしいこと（{len(manifest['warnings'])} 件）", [{"message": w} for w in manifest["warnings"]], ["message"]))
    renderer.document(sections)
    log.info("書き出しました: %s（ファイルの権限は 600）", outdir)
    return 0


def add_arguments(parser):
    parser.add_argument("--output-dir", required=True, metavar="DIR", help="書き出し先のディレクトリ（空か、まだないもの）")
    parser.add_argument("--force", action="store_true", help="書き出し先が空でなくても上書きする")
    g = parser.add_argument_group("対象のプロジェクト（組み合わせ可）")
    g.add_argument("--all", action="store_true", help="すべてのプロジェクト")
    g.add_argument("--project", action="append", metavar="PATH", help="プロジェクトのパス（例: docs/onboarding）。複数指定可")
    g.add_argument("--aap-export", metavar="DIR", help="aapstats export の書き出し先。AAP のプロジェクトが使うリポジトリを対象にする")
    parser.add_argument(
        "--mode",
        choices=("both", "export", "bundle", "none"),
        default="both",
        help="プロジェクトの書き出し方。both: エクスポートと git bundle の両方（既定）、export / bundle: どちらか、none: 定義だけ",
    )
    parser.add_argument("--export-timeout", type=int, default=600, metavar="SEC", help="1 つのプロジェクトのエクスポートを待つ秒数（既定: 600）")
