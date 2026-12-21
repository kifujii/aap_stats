# gitlab-config

移行先の GitLab に、移行元のユーザー、グループ、プロジェクトを移し、どのプロジェクトにも同じ標準の設定（常設ブランチ、ブランチの保護、lint の CI、AAP 用のデプロイトークン）を当てる playbook です。移行したあとは、新しいプロジェクトを標準の設定で作るときにも使います。

GitLab の API は `ansible.builtin.uri` で呼びます。使うのは ansible-core に標準で入っているモジュールと、`curl`、`git` だけです。EE や追加のコレクションは要りません。同じ定義を何度流しても、結果は変わりません。

移行の作業の順番とコマンドは、aapstats の資材の `docs/migration-runbook.md`（移行の手順書）に、事前の調整や準備は `docs/migration-checklist.md`（移行のチェックリスト）にまとめています。先にそちらを確かめてください。

## 構成

```
gitlab-config/
├── playbooks/              手順ごとの playbook（1 つずつ実行できる）と、全部を順に流す apply.yml
├── tasks/                  playbook から呼ぶ共通の処理
├── definitions/            移行元の定義（aapstats gitlab-export で書き出したもの）と、新しく作るプロジェクトの定義
├── files/
│   ├── ci-lint.yml.j2      共通のリポジトリに置く lint のジョブの定義（settings.yml の値から作る）
│   ├── project-gitlab-ci.yml.j2  各プロジェクトに置く .gitlab-ci.yml（共通のリポジトリを include するだけ）
│   └── user-notice.txt.j2  ユーザーに渡す案内の文面（仮のパスワードと、変更の手順）
├── env/<環境名>/
│   ├── connection.yml      接続先の GitLab
│   └── settings.yml        標準の設定（ブランチ、保護、CI、デプロイトークン）
├── imports/                移行元のプロジェクトのファイル（*.tar.gz と *.bundle）を置く。コミットしない
└── output/                 仮のパスワードの一覧、ユーザーごとの案内、デプロイトークンが出力される。コミットしない
```

## 移行の手順

### 1. 移行元で組み立てる

移行元で `aapstats gitlab-export` と `aapstats bundle` を実行すると、書き出した定義（`definitions/`）、プロジェクトのファイル（`imports/`）、移行先の設定（`env/<環境名>/`）が入った、このディレクトリができます。詳しくは aapstats の README と手順書を見てください。

書き出す前に、移行元のユーザーに公開メールアドレス（プロフィールの「Public email」）を設定してください。GitLab は、Merge Request や Issue の作成者を、公開メールアドレスで移行先のユーザーに結び付けます。公開メールアドレスが空のユーザーの作成者は、インポートを実行したユーザー（root など）に置き換わります。

<details>
<summary>bundle を使わずに置くとき</summary>

| gitlab-export で書き出したファイル | 置く場所 |
|---|---|
| `gitlab_users.yml`、`gitlab_groups.yml`、`gitlab_projects.yml` | `definitions/` |
| `manifest.yml` | `definitions/export_manifest.yml` |
| `projects/` の中身（`*.tar.gz` と `*.bundle`） | `imports/` |

`env/<環境名>/connection.yml`（接続先）と `settings.yml`（標準の設定）も作ります。

</details>

### 2. 移行先の管理サーバーで流す

移行先の GitLab に HTTPS で接続できる管理サーバーで、ansible-core で直接流します。

| 必要なもの | 確かめ方 |
|---|---|
| ansible-core 2.14 以降（RHEL 9 の標準のパッケージ） | `ansible --version` |
| curl、git | `curl --version`、`git --version` |
| 移行先の GitLab の管理者のトークン（スコープ `api`） | GitLab の画面の「ユーザー設定」→「アクセストークン」で作る |

トークンは、環境変数 `GITLAB_TOKEN` で渡します。コマンドの履歴に残さないよう、`read -rs` で入力します。

```
cd gitlab-config
read -rs GITLAB_TOKEN && export GITLAB_TOKEN     # トークンを貼り付けて Enter（画面には出ない）

# すべての手順を順に流す
ansible-playbook playbooks/apply.yml -e gitlab_env=<環境名>

# 1 つの手順だけ流す（例: プロジェクトの取り込み）
ansible-playbook playbooks/04_import_projects.yml -e gitlab_env=<環境名>

# 指定したプロジェクトだけ流す
ansible-playbook playbooks/05_projects.yml -e gitlab_env=<環境名> -e '{"gitlab_only": ["グループ/プロジェクト"]}'
```

### 3. 後始末

- `output/notices_<環境名>_<日時>/` の案内（1 人 1 ファイル）を、各ユーザーに個別に渡します。渡し終えたら、案内と `output/initial_passwords_<環境名>_<日時>.csv`（仮のパスワードの一覧）を消します。
- `output/deploy_tokens_<環境名>.yml` のデプロイトークンを aap-config の Vault（Source Control の認証情報）に入れたら、ファイルを消します。
- `imports/` のファイルを消します。

## 手順と順番

`apply.yml` は、次の順に流します。ユーザーを先に作るのは、Merge Request などの作成者を結び付けるためです。共通のリポジトリ（08）を 05 より先に整えるのは、各プロジェクトの `.gitlab-ci.yml` が共通のリポジトリを読むためです。

| 順 | playbook | 内容 |
|---|---|---|
| 1 | `01_users.yml` | ユーザーを作る。新しく作ったユーザーには仮のパスワードを付け、一覧（CSV）と、ユーザーごとの案内（1 人 1 ファイル）を `output/` に保存する（権限 600）。移行元で止められていたユーザーは、作ったあとに止める（案内は作らない） |
| 2 | `02_groups.yml` | グループを作る（親のグループから順に） |
| 3 | `03_group_members.yml` | グループのメンバーを割り当てる |
| 4 | `04_import_projects.yml` | プロジェクトを取り込む。エクスポートのファイルでインポートし（Merge Request、Issue なども移る）、失敗したら git bundle からコードだけを移す。移行先にすでにあるプロジェクトは取り込まない |
| 5 | `08_ci_templates.yml` | 共通のリポジトリ（`gitlab_ci_templates_project`）に lint のジョブの定義を置き（すでにあれば上書きしない）、各グループから読めるようにする。共通のリポジトリそのものは作らない |
| 6 | `05_projects.yml` | 各プロジェクトに標準の設定を当てる（常設ブランチ、保護、Merge Request の設定、`.gitlab-ci.yml`、古い lint の設定のファイルの削除）。`gitlab_new_projects.yml` のプロジェクトは、なければ作る |
| 7 | `06_project_members.yml` | プロジェクト単位のメンバーを割り当て、定義にない直接のメンバーを外す |
| 8 | `07_hooks.yml` | Webhook を作る |
| 9 | `09_deploy_tokens.yml` | AAP がリポジトリを読むための、グループのデプロイトークン（読み取り専用）を作る |

## 新しいプロジェクトを作るとき

`definitions/gitlab_new_projects.yml` にプロジェクトを書いて、`05_projects.yml` を流します。常設ブランチ（main、devel）、ブランチの保護、`.gitlab-ci.yml` がそろった状態で作られます。プロジェクト単位のメンバーを書いたときは、`06_project_members.yml` も流します。

## 標準の設定（`env/<環境名>/settings.yml`）

| 変数 | 内容 |
|---|---|
| `gitlab_runner_available` | Runner があるか。`true` にすると「パイプラインが成功しないとマージできない」を有効にする。Runner がない環境で有効にすると、どの Merge Request もマージできなくなる |
| `gitlab_standard_branches`、`gitlab_protection` | 常設ブランチと保護。既定では、誰も直接 push できず、Developer 以上がマージできる |
| `gitlab_ci_templates_project`、`gitlab_ci_templates_ref`、`gitlab_ci_template_file` | 共通のリポジトリのパス（お客様の環境のパスに書き換える）、読むブランチ、lint のジョブの定義のファイル（既定は `/templates/lint.yml`） |
| `gitlab_ci_old_files` | lint の規則のファイル。共通のリポジトリの直下に置く。移行したプロジェクトからは消し、lint のジョブが実行時にプロジェクトの直下に写す |
| `gitlab_ci_lint_image`、`gitlab_ci_lint_fetch`、`gitlab_ci_lint_rules`、`gitlab_ci_lint_jobs` | lint のジョブのイメージ、規則の取り方（`git` か `embed`）、動かす条件、ジョブの名前とコマンド。共通のリポジトリにジョブの定義がないときに、この値から作る（下の「lint と CI の共通化」） |
| `gitlab_deploy_token_groups` | デプロイトークンを作るグループ |
| `gitlab_prune_project_members` | 定義にない、プロジェクトの直接のメンバーを外すか（既定は外す） |
| `gitlab_notice_contact` | ユーザーごとの案内に書く問い合わせ先 |

## lint と CI の共通化

lint の規則（`.ansible-lint`、`.yamllint`）とジョブの定義を、共通のリポジトリ 1 か所に置きます。各プロジェクトの `.gitlab-ci.yml` は、共通のリポジトリのジョブの定義を include する数行だけにします。規則やジョブを直すときは、共通のリポジトリだけを直せば、全プロジェクトに反映されます。

```
共通のリポジトリ（gitlab_ci_templates_project）
├── .ansible-lint、.yamllint    lint の規則（gitlab_ci_old_files）。移行元から持ってくるか、先に置いておく
└── templates/lint.yml          lint のジョブの定義（gitlab_ci_template_file）。なければ 08 が作って置く

各プロジェクト
└── .gitlab-ci.yml              共通のリポジトリの templates/lint.yml を include するだけ（05 が置き換える）
```

**ジョブの定義の作り方**: `08_ci_templates.yml` は、共通のリポジトリの常設ブランチにジョブの定義がなければ、`settings.yml` の `gitlab_ci_lint_*` の値から `files/ci-lint.yml.j2` で作って置きます。すでにあれば上書きしません。置いたあとは、共通のリポジトリのファイルを直接直します。gitlab-config を流し直しても、直した内容は残ります。

**規則の取り方**（`gitlab_ci_lint_fetch`）: lint のジョブは、規則のファイルをプロジェクトの直下に用意してから、`gitlab_ci_lint_jobs` のコマンドを動かします。規則のファイルが移行元と同じ場所にあるので、lint のコマンド（ラッパーのスクリプトなど）を変えずに使えます。

| 値 | 規則の取り方 | イメージに要るもの | 規則を直す場所 |
|---|---|---|---|
| `git`（既定） | ジョブの最初に、共通のリポジトリを CI/CD ジョブトークンで `git clone` し、規則のファイルを写す | `git` | 共通のリポジトリの直下の規則のファイル |
| `embed` | 08 を流したときの規則の中身を、ジョブの定義に埋め込む。ジョブの最初に、ファイルとして書き出す | なし | 共通のリポジトリのジョブの定義の中 |

**共通化しないプロジェクト**: `.gitlab-ci.yml` に lint 以外のジョブがあるプロジェクトは、`definitions/gitlab_projects.yml`（または `gitlab_new_projects.yml`）のそのプロジェクトに `ci: false` を書きます。05 は、そのプロジェクトの `.gitlab-ci.yml` を置き換えず、規則のファイルも消しません。

## 注意

- **インポート元の設定を一時的に変えます。** エクスポートのファイルを取り込むには、GitLab 全体の設定「インポート元」で GitLab のエクスポートが有効になっている必要があります。無効なら、`04_import_projects.yml` が一時的に有効にし、終わったら元に戻します。有効にした直後は設定が GitLab 全体に行き渡っておらず、インポートが「インポート元が無効」で失敗することがあります。その場合は、失敗したプロジェクトを消して、やり直します（既定で最大 10 回、30 秒おき）。検証では、行き渡るまで 2 分ほどかかりました。GitLab の管理者の担当が別のときは、事前に調整してください。
- **インポートで付いたメンバーを外します。** インポートすると、移行元でグループから引き継いでいた権限と、インポートを実行したユーザーが、プロジェクトの直接のメンバーとして付きます。そのままでは、グループのメンバーを外してもプロジェクトの権限が残るため、`06_project_members.yml` が定義にない直接のメンバーを外します。
- **共通のリポジトリは、公開範囲を変えずに共有します。** 公開範囲を internal にする方法は、グループが private のときに使えません。そのため、各トップレベルのグループと Reporter（読み取り）で共有し、CI/CD ジョブトークンの許可リストにも各グループを入れています。
- **仮のパスワードの変更は強制されません。** 移行元のパスワードは GitLab の API で読み出せないため、引き継げません。新しく作るユーザーには、ランダムな仮のパスワードを設定します。このパスワードは期限切れにならず、すぐに Web と HTTPS の git で使えます。ユーザーごとの案内に、最初にパスワードを変える手順を書いています。
  - 管理者があとからパスワードを設定し直すと、GitLab はそのパスワードを期限切れとして扱い、git の操作を拒否します。ユーザーが期限切れ用の画面（`/-/user_settings/password/new`）でパスワードを変えるまで解除されません。通常の設定画面で変えても解除されないため、パスワードを設定し直したユーザーには、この画面を案内してください。
- **git bundle で移したプロジェクトには、コードしか移りません。** Merge Request、Issue、Wiki などは移りません。
- 失敗したインポートのプロジェクトを消すときは、GitLab 19 の手順（削除予定の印を付けてから、完全に削除する）で消します。
