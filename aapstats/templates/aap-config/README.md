# aap-config

AAP のリソース（組織、認証情報、プロジェクト、ジョブテンプレートなど）を、YAML の定義から作成・更新する playbook です。移行のときは `aapstats export` で書き出した定義を適用し、移行したあとは新しい自動処理のリリースにも使います。

リソースの作成には、EE に入っている `ansible.controller` と `ansible.platform` のモジュールを使います。同じ定義を何度流しても、結果は変わりません。

移行の作業の順番とコマンドは、aapstats の資材の `docs/migration-runbook.md`（移行の手順書）に、事前の調整や準備は `docs/migration-checklist.md`（移行のチェックリスト）にまとめています。先にそちらを確かめてください。

## 構成

```
aap-config/
├── playbooks/          リソースの種別ごとの playbook（1 つずつ実行できる）と、全部を順に流す apply.yml
├── objects/            リソースの定義（aapstats export で書き出したもの）
├── env/<環境名>/
│   ├── connection.yml  接続先の AAP
│   ├── mapping.yml     移行元の値 → この環境の値の置き換え（GitLab の URL、実行環境のイメージ、インスタンスグループ、認証情報の秘密でない入力値）
│   ├── mapping_values.yml  移行元で使っている値の一覧（mapping.yml を書くときの材料）
│   ├── vault_template.yml  秘密の値のひな形（値は空）
│   ├── vault.yml       暗号化していない秘密の値（通常は作らない。作ってもコミットされない）
│   └── vault.enc.yml   秘密の値（ansible-vault で暗号化したもの。コミットする）
├── env/no_vault.yml    秘密の値のファイルがないときに読む空のファイル
└── inventory/hosts.yml localhost だけのインベントリ（AAP の API を呼ぶだけのため）
```

`aapstats bundle` を使うと、`objects/` と `env/<環境名>/`（`vault.yml` と `vault.enc.yml` を除く）が入った状態で、このディレクトリができます。

## 秘密の値

各 playbook は、`env/<環境名>/` の `vault.yml`、`vault.enc.yml` の順に探し、最初に見つかったものを読みます。どちらもなければ `env/no_vault.yml`（空）を読みます。

暗号化していないファイルを残さないよう、ひな形を先に暗号化してから、暗号化したまま編集します。

```
cp env/<環境名>/vault_template.yml env/<環境名>/vault.enc.yml
ansible-vault encrypt env/<環境名>/vault.enc.yml        # Vault のパスワードを決める
ansible-vault edit env/<環境名>/vault.enc.yml           # 空の "" に、移行先で使う値を書く
ansible-vault view env/<環境名>/vault.enc.yml | grep -n '""'   # 何も出なければ、入れ忘れはない
```

- 04（認証情報）と 16（Authentication Method）は、値が空の項目が残っていると、リソースを作る前に止まり、空の項目の名前を示します。値は画面に出しません。
- 秘密の値を使う playbook は、秘密の値を画面に出しません（`no_log`）。エラーの理由を調べるときだけ、ダミーの値で `-e aap_no_log=false` を付けます。

## 実行のしかた

### 移行先の AAP のジョブとして流す（標準）

このディレクトリを移行先の GitLab のリポジトリに置き、移行先の AAP のジョブテンプレートから `playbooks/apply.yml` を流します。移行先の AAP の実行環境に入っている `ansible.controller` と `ansible.platform` を使うので、手元に Ansible は要りません。

ジョブテンプレートには、次のものを設定します（作り方は手順書を見てください）。

| 項目 | 設定する値 |
|---|---|
| プロジェクト | このリポジトリ（Source Control の認証情報で読む） |
| インベントリ | `localhost` だけのインベントリ（変数 `ansible_connection: local`） |
| Playbook | `playbooks/apply.yml`（1 つの種別だけ流すときは、その playbook） |
| 認証情報 | 「Red Hat Ansible Automation Platform」の認証情報（移行先の AAP の URL と、Write スコープのトークン）と、「Vault」の認証情報（`vault.enc.yml` のパスワード） |
| 追加の変数 | `aap_env: <環境名>` |

### コマンドラインで流す

`ansible.controller` と `ansible.platform` のコレクションが入った環境（EE など）で流します。トークンは、環境変数 `AAP_TOKEN` か、Vault の `vault_aap_token` で渡します。

```
# すべての種別を、番号の順に適用する
ansible-playbook playbooks/apply.yml -e aap_env=<環境名> --ask-vault-pass

# 1 つの種別だけ適用する（例: プロジェクト）
ansible-playbook playbooks/07_projects.yml -e aap_env=<環境名> --ask-vault-pass

# 指定した名前のリソースだけ適用する
ansible-playbook playbooks/12_job_templates.yml -e aap_env=<環境名> --ask-vault-pass -e '{"aap_only": ["月次パッチ適用"]}'
```

## 種別と順番

| 番号 | 種別 | 備考 |
|---|---|---|
| 01 | 組織 | |
| 02 | チーム | |
| 03 | カスタム認証情報タイプ | |
| 04 | 認証情報 | 組織に属さない認証情報は、`mapping.yml` の `aap_credential_default_owner` を持ち主にして作る。環境によって変わる秘密でない入力値（GitLab のユーザー名など）は、`mapping.yml` の `credential_inputs` で上書きする |
| 05 | 実行環境 | イメージは `mapping.yml` で置き換える |
| 06 | 組織の設定 | 既定の実行環境、Galaxy 認証情報、インスタンスグループ |
| 07 | プロジェクト | GitLab の URL は `mapping.yml` で置き換える。同期の完了を待つ |
| 08 | インベントリ | |
| 09 | インベントリソース | 作ったあとに同期し、終わるまで待つ（ホストを取り込む）。同期しないときは `-e aap_sync_inventory_sources=false`、待つ時間（秒、既定 600）は `-e aap_inventory_sync_timeout=900` |
| 10 | ホスト | インベントリソースのないインベントリだけ |
| 11 | グループ | 先にグループを作り、そのあとで子のグループを結び付ける |
| 12 | ジョブテンプレート | プロジェクトが同期済みで、Playbook がそろっている必要がある |
| 13 | ワークフロー | ノードとつながりを作り直す |
| 14 | スケジュール | |
| 15 | チームのロール | 対象の ID を名前から引いてから割り当てる |
| 16 | Authentication Method | |
| 17 | 認証のマッピング | |

## 定義を更新するとき

1. 移行元で `aapstats export` を実行し、書き出したファイル（`01_`〜`17_` と `manifest.yml`）を `objects/` に置きます。`mapping_values.yml` と `vault_template.yml` は、`env/<環境名>/` に置きます。
2. `mapping_values.yml` に新しい値があれば、`mapping.yml` に置き換え先を書きます。GitLab をデプロイトークンで読むときは、Source Control の認証情報のユーザー名を `credential_inputs` に書き、トークンを Vault の `password` に入れます。
3. `vault_template.yml` に新しい秘密の値があれば、`vault.enc.yml` に値を足します（`ansible-vault edit env/<環境名>/vault.enc.yml`）。
4. 変更をコミットして push し、変更した種別の playbook を流します。

## 注意

- 移行元の値に含まれる Jinja2 の式（`{{ }}`）には、`!unsafe` の印が付いています。適用するときに展開されず、書かれたとおりに登録されます。
- 変数の項目（ホスト・グループ・インベントリの変数、`extra_vars`、`source_vars`）は、YAML の文字列から辞書に変えてモジュールに渡します。
- 暗号化していない `env/*/vault.yml` は、`.gitignore` でコミットしないようにしています。暗号化した `vault.enc.yml` だけをコミットします。
- チェックモード（ジョブテンプレートの「Job type」を「Check」、コマンドラインなら `--check`）で流すと、AAP を変更せずに、定義と違うリソースだけが `changed` になります。「ワークフロー」（ノードを毎回作り直す）と「Authentication Method」（秘密の値を比べられない）は、定義と同じでも `changed` になります。認証情報は、秘密の値の違いだけでは `changed` にしません。インベントリソースの同期は行いません。
