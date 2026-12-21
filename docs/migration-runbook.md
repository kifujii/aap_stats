# 移行の手順書

AAP と GitLab を、移行元から移行先へ移す作業を、実行する順に書いたものです。どのサーバーで、どのコマンドを実行し、何を確かめるかを、1 手順ずつ書いています。

この手順書は、次の 2 つが済んでいることを前提にしています。

- 移行するリソースが決まっている。判断を書き終えた判断シート（CSV）があり、`plan` で問題が 0 件になっている
- 関係者との事前の調整が済んでいる（[移行のチェックリスト](migration-checklist.md)の「1. 関係者との事前の調整」）

**目次**

- [用語](#用語)
- [登場するサーバーと、運ぶもの](#登場するサーバーと運ぶもの)
- [この手順で扱う秘密の値](#この手順で扱う秘密の値)
- [全体の流れ](#全体の流れ)
- [A. 事前の準備（移行の数日前まで）](#a-事前の準備移行の数日前まで)
- [B. 移行元で書き出し、組み立てる](#b-移行元で書き出し組み立てる)
- [C. 移行先の GitLab に移す](#c-移行先の-gitlab-に移す)
- [D. aap-config を移行先の GitLab に置く](#d-aap-config-を移行先の-gitlab-に置く)
- [E. 移行先の AAP に移す](#e-移行先の-aap-に移す)
- [F. 後始末](#f-後始末)
- [うまくいかないとき](#うまくいかないとき)

## 用語

| 用語 | 意味 |
|---|---|
| aapstats | 移行元の AAP と GitLab から情報を読み、移行に使うファイルを作るツール。`python3 -m aapstats <コマンド>` で実行する |
| 判断シート | リソースごとに「移行する / 移行しない」を書いた CSV。aapstats の `report` で作り、人が判断を書き込む |
| gitlab-config | 移行先の GitLab に、ユーザー、グループ、プロジェクトを作る Ansible の playbook 一式。aapstats の `bundle` が、移行元から書き出したものを入れて組み立てる |
| aap-config | 移行先の AAP に、組織、認証情報、ジョブテンプレートなどを作る Ansible の playbook 一式。aapstats の `bundle` が組み立てる |
| 流す | playbook やジョブを実行すること |
| Vault | Ansible の、ファイルを暗号化する仕組み。aap-config は、秘密の値を Vault で暗号化したファイル（`vault.enc.yml`）から読む |
| デプロイトークン | GitLab のリポジトリを読むためだけのトークン。ユーザー名とトークンの組で使う |
| `PLAY RECAP` | playbook の実行の最後に出る集計の行。`failed=0` なら、失敗した処理はない |
| 終了コード | コマンドが終わったときの結果の番号。直後に `echo $?` で表示し、`0` なら成功 |

## 登場するサーバーと、運ぶもの

移行元と移行先の両方につながるサーバーはありません。移行元で作ったファイルは、USB メモリなどの媒体か、共有ファイルサーバーを介してコピーし、移行先に運びます。どちらを使うかは、お客様の決まりに従います。

| 場所 | 役割 | 必要なもの |
|---|---|---|
| 移行元の作業サーバー | 移行元の AAP と GitLab から書き出し、移行先に運ぶものを組み立てる | aapstats（`/opt/aapstats` に置いたもの）、Python 3.9 以降と `requests`、移行元の AAP と GitLab に HTTPS でつながること |
| 移行先の管理サーバー | 移行先の GitLab に移す。aap-config を移行先の GitLab に置く | ansible-core 2.14 以降、curl、git、移行先の GitLab に HTTPS でつながること |
| 移行先の AAP（画面） | aap-config をジョブとして流し、AAP のリソースを作る | ブラウザー |
| 移行先の GitLab（画面） | 結果を確かめる。aap-config のリポジトリを作る | ブラウザー |

移行元から移行先へ運ぶのは、`bundle.tar.gz` と `bundle.tar.gz.sha256`（B-7 で作るファイル）だけです。`bundle.tar.gz` には、GitLab のプロジェクトの中身（お客様のデータ）が入っています。秘密の値（パスワードやトークン）は入っていません。

> **確認が必要**: 移行先の管理サーバーは、まだ決まっていません。ansible-core と curl、git が入っていて、移行先の GitLab に HTTPS でつながるサーバーを決めてください。RHEL 9 なら、`dnf install ansible-core git` で入ります。

## この手順で扱う秘密の値

この手順では、次のトークンとパスワードを扱います。移行元と移行先で名前が似ているものがあるので、この表の名前で呼び分けます。どれも、画面やファイルに表示されたら、組織で決めた保管先（パスワード管理ツールなど）にすぐ写し、メモ帳やチャットには貼らないでください。

| 名前 | どちらの環境のものか | 作る手順 | 使う手順 | 使い終わったら |
|---|---|---|---|---|
| 移行元の AAP のトークン | 移行元の AAP（Read。システム監査者のユーザーで作る） | 事前に用意する（aapstats の README の「3. AAP でトークンを作る」） | A-1、B-2、B-3（aapstats が移行元の AAP を読むのに使う） | 移行元の AAP を止めるまで使い続ける |
| 移行元の GitLab の管理者のトークン | 移行元の GitLab（管理者。スコープ `api`、`read_repository`） | 事前に用意する（aapstats の README の「gitlab-export」） | B-4（aapstats が移行元の GitLab から書き出すのに使う） | 移行が終わったら失効させる |
| 移行先の GitLab の管理者のトークン | 移行先の GitLab（管理者。スコープ `api`） | A-3 | C-3、D-4 | F で失効させる |
| 移行先の AAP のトークン | 移行先の AAP（Write） | A-3 | E-2 | 移行のあとも aap-config で使う（A-3 を参照） |
| プロジェクト用デプロイトークン | 移行先の GitLab | C-3 で gitlab-config が作る | D-2（AAP のプロジェクトが、移行先の GitLab のリポジトリを読むのに使う） | ファイルを F で消す（トークン自体は使い続ける） |
| aap-config 用デプロイトークン | 移行先の GitLab | D-5 | E-2（AAP が aap-config のリポジトリを読むのに使う） | 使い続ける |
| Vault のパスワード | 移行先（aap-config の `vault.enc.yml` を暗号化する） | D-2 | E-2 | 使い続ける（忘れると `vault.enc.yml` を開けなくなる） |

移行元の 2 つのトークンは、移行元の作業サーバーの aapstats の設定ファイル（`--profile source`）に、事前に登録しておきます。移行の当日に新しく作るのは、移行先の 2 つのトークン（A-3）です。

## 全体の流れ

```
移行元の作業サーバー                   移行先の管理サーバー                 移行先の AAP（画面）
───────────────────────────            ───────────────────────────           ─────────────────────
B. 書き出す（export、gitlab-export）
   組み立てる（bundle）
   bundle.tar.gz を作る
          │ USB メモリや共有ファイルサーバーを介してコピーする
          └──────────────────────→  C. GitLab に移す（gitlab-config）
                                       プロジェクト用デプロイトークンを受け取る
                                    D. aap-config に値を入れ、暗号化して
                                       移行先の GitLab に push する
                                                  │
                                                  └──────────────────→  E. ジョブを動かす設定を作り、
                                                                           aap-config を流す
```

移行先の AAP のプロジェクトは、移行先の GitLab からリポジトリを読みます。そのため、GitLab を先に移します。

この手順書では、次の書き方をします。

- `<移行先の GitLab>` のような山かっこは、実際の値に置き換えます（例: `https://gitlab.example.com`）。山かっこごと置き換え、山かっこは残しません。
- 環境名は `target` とします。
- 「期待する結果」と違う結果が出たら、先に進まず、[うまくいかないとき](#うまくいかないとき)を見てください。そこにない症状のときは、作業を止めて、移行の責任者に相談してください。

## A. 事前の準備（移行の数日前まで）

### A-1. 移行元の作業サーバーで、aapstats が動くことを確かめる

```
export PYTHONPATH=/opt/aapstats      # どのディレクトリからでも python3 -m aapstats で実行できるようにする
python3 -m aapstats --profile source info
```

期待する結果: 「接続先」の表の `host` に移行元の AAP の URL が出て、`user_role` が「システム監査者」か「システム管理者」。

`--profile source` は、aapstats の設定ファイル（`/etc/aapstats/config.ini` か `~/.config/aapstats/config.ini`）の、移行元の接続先を指します。設定のしかたは、aapstats の README の「導入」を見てください。

### A-2. 移行先の管理サーバーで、必要なものがそろっていることを確かめる

```
ansible --version          # 1 行目が ansible [core 2.14.x] 以降
curl --version
git --version
curl -sS -o /dev/null -w '%{http_code}\n' <移行先の GitLab>/users/sign_in     # 200 が出る
```

### A-3. 移行先のトークンを用意する

| トークン | 作る場所 | 権限 |
|---|---|---|
| 移行先の GitLab の管理者のトークン | 移行先の GitLab に管理者でログインし、右上のアイコン →「Edit profile」→「Access tokens」→「Add new token」 | スコープ `api` |
| 移行先の AAP のトークン | 移行先の AAP に管理者でログインし、右上のユーザー名 →「User details」→「Tokens」→「Create token」 | Write |

- 作ったトークンは、その場でしか表示されません。保管先に写します。
- 移行先の GitLab の管理者のトークンの有効期限は、移行の日の数日後にします。
- 移行先の AAP のトークンは、移行のあとも aap-config のジョブ（E-5 で作る `aap-config-apply`）が使います。有効期限が切れるとジョブが失敗するので、期限と、期限が来たときに作り直す担当者を決めておきます。

> **確認が必要**: 移行先の AAP のトークンを、管理者のユーザーで作るか、aap-config 専用のユーザーを作るかは、移行先の運用に合わせて決めてください。

### A-4. 書き出しと組み立てを、一度試す

移行元の作業サーバーで、[B-2](#b-2-判断シートを最新にし問題がないことを確かめる) から [B-6](#b-6-移行先に運ぶものを組み立てる) までを一度実行します。次のことを確かめます。

- エラーが出ない
- B-5 の「確かめてほしいこと」に、公開メールアドレスが空のユーザーが出ない（出たら、当日までに設定してもらう）
- B-6 の「移行先で確かめること・書き込むこと」に何が出るか。実行環境のイメージやインスタンスグループのように、移行先の担当者に確かめる必要があるものは、この時点で確かめておく

> **注意**: 試しで組み立てた gitlab-config を、移行先で流さないでください。流すと、そのときのプロジェクトが移行先にできます。gitlab-config は、移行先にすでにあるプロジェクトを取り込み直さないため、当日に流しても、当日の書き出しの内容が移行先に入りません。

## B. 移行元で書き出し、組み立てる

ここからが移行の当日の作業です。B の作業は、すべて移行元の作業サーバーで行います。

### B-1. 利用者に変更を止めてもらい、作業の準備をする

移行元の GitLab への push、Merge Request、Issue の作成と、移行元の AAP の設定の変更を止めてもらいます。止まったことを確かめてから、次に進みます。この後に加えた変更は、移行先に移りません。

作業用のディレクトリを作り、判断を書き終えた判断シートをコピーします。

```
export PYTHONPATH=/opt/aapstats
mkdir -p ~/migration && cd ~/migration
cp <判断を書き終えた判断シートのパス> ~/migration/判断シート.csv
```

以降の B の手順は、`~/migration` で実行します。

### B-2. 判断シートを最新にし、問題がないことを確かめる

判断を書いたあとに AAP の設定が変わっていないかを確かめるため、判断シートを最新の状態で出し直します。前回の判断（判断、判断の理由、判断者）は引き継がれます。

> **修正シートを使うとき**: 移行するときに名前や組織を直すリソースがあり、修正シート（README の「移行するときに名前や組織を直す（修正シート）」）を作ってあるときは、修正シートを `~/migration/修正シート.csv` に置き、下の plan のコマンドの `--decisions 判断シート_当日.csv` のあとに `--modifications 修正シート.csv` を付けます。B-3 の export にも同じものを付けます。

```
python3 -m aapstats --profile source report --format csv --lang ja \
    --decisions 判断シート.csv -o 判断シート_当日.csv
python3 -m aapstats --profile source plan --decisions 判断シート_当日.csv \
    --annotate 判断シート_当日_確認.csv | tee plan_当日.txt
echo $?                                    # plan の終了コード
```

期待する結果:

- report の警告に「前回の判断シートにあった … 件が、AAP に見つかりません」が出ない
- plan の終了コードが `0`
- `plan_当日.txt` の「問題」の表に、エラーがない
- 修正シートを使うときは、`plan_当日.txt` の「修正」の表の件数が、修正シートの行の数と同じで、「移行する」がすべて「はい」

違ったときは、次のとおり対応します。

| 結果 | 対応 |
|---|---|
| report の警告に「… 件が、AAP に見つかりません」が出た | 判断を書いたあとに、移行元の AAP でリソースが削除された。警告に出たリソースを移さなくてよいかを、判断した人に確かめる |
| plan の終了コードが `3` | `判断シート_当日_確認.csv` を Excel で開き、「確認の結果」が「エラー」の行を、判断した人に直してもらう。直してもらったファイルを `判断シート_当日.csv` という名前で保存し直し、上の plan のコマンドをもう一度実行する（`判断シート_当日_確認.csv` も、そのまま plan に渡せる） |

判断した人に当日連絡がつかず、エラーを直せないときは、移行を中止するかどうかを移行の責任者が決めます。


### B-3. AAP の定義を書き出す

```
python3 -m aapstats --profile source export --decisions 判断シート_当日.csv --output-dir export/
echo $?
```

修正シートを使うときは、`--decisions 判断シート_当日.csv` のあとに `--modifications 修正シート.csv` を付けます（B-2 の plan と同じもの）。

インベントリのインスタンスグループを書き出さないと決めたとき（移行のチェックリストの「2. 移行元での準備」）は、`--no-inventory-instance-groups` も付けます。

期待する結果: 終了コードが `0`。`export/` に `01_organizations.yml` から `17_authenticator_maps.yml` までと、`manifest.yml`、`mapping_values.yml`、`vault_template.yml` ができる。

画面の「確かめてほしいこと」の表に出た内容は、メモしておきます（例: サーベイのパスワードの既定値は書き出さないため、E-7 で移行先の画面で入れ直す）。

### B-4. GitLab の定義とプロジェクトを書き出す

AAP が使うリポジトリは、`--aap-export export/` を付けると自動で対象になります。AAP から使われないプロジェクトは、`--project` で 1 つずつ指定します。

> **注意: 共通の CI のリポジトリは、必ず `--project` で指定してください。**
> 共通の CI のリポジトリは、各プロジェクトの lint と CI の定義をまとめて置くリポジトリです。名前（パス）はお客様の環境で決まります。ここでは `<共通の CI のリポジトリ>` と書きます（例: `platform/ci-templates`）。移行元の GitLab で、どのリポジトリかを移行の責任者に確かめてから書き出してください。
>
> - このリポジトリは AAP から使われないため、`--aap-export` だけでは書き出されません。
> - gitlab-config（C-3）は、移行先の GitLab にこのリポジトリがあるものとして lint の設定を置きます。書き出し忘れると、C-3 が「共通のリポジトリを調べる」のところで止まります。
> - 移行先では、C-2 で `settings.yml` の `gitlab_ci_templates_project` に同じパスを書きます。
> - 移行元にこのリポジトリがないときは、C-3 の前に、移行先の GitLab にリポジトリを作り、そのパスを `gitlab_ci_templates_project` に書きます。

AAP が使うリポジトリと、共通の CI のリポジトリを移すとき:

```
python3 -m aapstats --profile source gitlab-export --aap-export export/ \
    --project <共通の CI のリポジトリ> --output-dir gitlab/
```

ほかのプロジェクト（資料など）も移すとき（事前に決めた一覧のプロジェクトの数だけ `--project` を並べる）:

```
python3 -m aapstats --profile source gitlab-export --aap-export export/ \
    --project <共通の CI のリポジトリ> --project docs/onboarding --output-dir gitlab/
```

期待する結果: 画面の「プロジェクト」の表に `<共通の CI のリポジトリ>` があり、すべてのプロジェクトの `export` と `bundle` が「成功（… バイト…）」。`<共通の CI のリポジトリ>` がないときは、`rm -rf gitlab/` で消してから、`--project <共通の CI のリポジトリ>` を付けて実行し直します。

「確かめてほしいこと」に出たものは、次のとおり対応します。

| 内容 | 対応 |
|---|---|
| 公開メールアドレスが空のユーザー | 移行元の GitLab の管理者に設定してもらい、`rm -rf gitlab/` で消してから、B-4 をもう一度実行する。当日に設定できないときは、そのユーザーが作った Merge Request や Issue の作成者が移行先で管理者に置き換わることを関係者に伝えて、先に進む |
| エクスポートに失敗したプロジェクト | git bundle が「成功」なら、そのプロジェクトはコードだけ移る。Merge Request などを移す必要があるなら、B-4 をもう一度実行する |

### B-5. 移行元の作業の結果を確かめる

ここまでに、次のファイルができていることを確かめます。

```
ls ~/migration
# 判断シート.csv  判断シート_当日.csv  判断シート_当日_確認.csv  plan_当日.txt  export  gitlab
```

### B-6. 移行先に運ぶものを組み立てる

```
python3 -m aapstats bundle --export export/ --gitlab gitlab/ --output-dir bundle/ --env target \
    --target-gitlab-url <移行先の GitLab> --target-aap-url <移行先の AAP>
echo $?
cp plan_当日.txt bundle/                   # 移行先で、移行したものと比べるため（E-7）
```

期待する結果: 終了コードが `0`。`bundle/` に `gitlab-config/`、`aap-config/`、`manifest.yml` ができ、画面に「移行先で確かめること・書き込むこと」の一覧が出る。

この一覧は、移行先で C と D の手順の中で片付けます。一覧は `bundle/manifest.yml` の `todo` にも保存されているので、移行先でも見られます（C-1）。

### B-7. 1 つのファイルにまとめ、移行先に運ぶ

```
tar czf bundle.tar.gz -C bundle .
sha256sum bundle.tar.gz > bundle.tar.gz.sha256
```

`bundle.tar.gz.sha256` には、`bundle.tar.gz` のハッシュ値（ファイルの中身から計算した値）が入ります。運ぶ途中で、ファイルが壊れたり、コピーが途中で切れたりしていないかを、移行先で確かめるため（C-1）に作ります。ファイルを書き換えられていないことの証明にはなりません（ハッシュ値のファイルも一緒に運ぶため）。

`bundle.tar.gz` と `bundle.tar.gz.sha256` を、お客様の決まりに従って、USB メモリなどの媒体か共有ファイルサーバーを介して、移行先の管理サーバーにコピーします。

## C. 移行先の GitLab に移す

C の作業は、移行先の管理サーバーで行います。

### C-1. 運んできたファイルを展開し、片付ける一覧を表示する

```
mkdir -p ~/migration && cd ~/migration
cp <運んできたファイルの場所>/bundle.tar.gz <運んできたファイルの場所>/bundle.tar.gz.sha256 .
sha256sum -c bundle.tar.gz.sha256          # bundle.tar.gz: OK と出る（運ぶ途中で壊れていない）
umask 077 && tar xzf bundle.tar.gz
ls                                          # aap-config  gitlab-config  manifest.yml  plan_当日.txt などが出る
sed -n '/^todo:/,$p' manifest.yml           # 移行先で確かめること・書き込むことの一覧
```

`<運んできたファイルの場所>` は、USB メモリなら移行先の管理サーバーにつないだときの場所（例: `/media/usb`）、共有ファイルサーバーなら、ファイルを置いたディレクトリ（移行先の管理サーバーからマウントした場所など）です。

一覧の各項目は、先頭のファイル名で、どの手順で片付けるかが分かります。

| 一覧の項目の先頭 | 片付ける手順 |
|---|---|
| `gitlab-config/env/target/settings.yml` | C-2 |
| `aap-config/env/target/mapping.yml` | D-1 |
| `aap-config/env/target/mapping.yml と vault.enc.yml` | D-1 と D-2 |
| `aap-config/env/target/vault_template.yml` | D-2 |

### C-2. GitLab の標準の設定を確かめる

`~/migration/gitlab-config/env/target/settings.yml` を開き、次の値を書き換えます。

| 設定 | 書く値 |
|---|---|
| `gitlab_runner_available` | 移行先に GitLab Runner があれば `true`、なければ `false` |
| `gitlab_notice_contact` | ユーザーに渡す案内に書く問い合わせ先（例: `"情報システム部 GitLab 担当（内線 1234）"`） |
| `gitlab_ci_templates_project` | B-4 で `--project` に指定した `<共通の CI のリポジトリ>` のパス。最初は例の値（`platform/ci-templates`）が入っているので、違うときは書き換える |
| `gitlab_ci_lint_image`、`gitlab_ci_lint_fetch`、`gitlab_ci_lint_rules`、`gitlab_ci_lint_jobs` | lint のジョブのイメージ、規則の取り方（`git` か `embed`）、動かす条件、ジョブの名前とコマンド。チェックリストの準備で決めた値を書く。共通のリポジトリにジョブの定義（`templates/lint.yml`）がまだないときだけ使う |

`gitlab_deploy_token_groups` には、AAP がリポジトリを読むグループが入っています（B-6 で自動で決めたもの）。変える必要はありません。

### C-3. gitlab-config を流す

```
cd ~/migration/gitlab-config
read -rs GITLAB_TOKEN && export GITLAB_TOKEN      # 移行先の GitLab の管理者のトークンを貼り付けて Enter（画面には出ない）
ansible-playbook playbooks/apply.yml -e gitlab_env=target 2>&1 | tee ../gitlab-apply.log
```

期待する結果: 最後の `PLAY RECAP` の行が `failed=0`。

- 途中の「インポートする（1 回目）」で `FAILED - RETRYING` が何回か出ることがあります。GitLab 全体の設定が行き渡るのを待っているためで、異常ではありません（2 分ほど続くことがあります）。
- 途中で止まったときは、原因を直してから、同じ `ansible-playbook` のコマンドをもう一度実行します。すでに作ったものは作り直さないので、何度実行してもかまいません。
- ログ（`gitlab-apply.log`）には、トークンやパスワードの値は出ません。

### C-4. 取り込みの結果を確かめる

`gitlab-apply.log` に、プロジェクトごとの取り込み方が出ます。

```
grep -A40 'TASK \[結果\]' ../gitlab-apply.log | grep -E '"path"|"result"'
```

| 結果 | 意味 | すること |
|---|---|---|
| `インポートした（Merge Request、Issue などを含む）` | すべて移った | なし |
| `git bundle でコードだけを移した` | Merge Request、Issue などは移っていない | ログの「インポートの結果」で理由を確かめ、関係者に伝える |
| `すでにあるため取り込まない` | 移行先に同じパスのプロジェクトがすでにあった | [うまくいかないとき](#うまくいかないとき)を見る |

移行先の GitLab の画面でも、次のことを確かめます。

- 「Admin」→「Settings」→「General」→「Import and export settings」の「Import sources」が、作業の前と同じ設定に戻っている
- 主なプロジェクトを開き、ブランチ、Merge Request、Issue が移っている

### C-5. プロジェクト用デプロイトークンを確かめる

AAP のプロジェクトが、移行先の GitLab のリポジトリを読むためのトークンです。gitlab-config が、C-2 の `gitlab_deploy_token_groups` のグループごとに作りました。D-1 と D-2 で使います。

```
cat ~/migration/gitlab-config/output/deploy_tokens_target.yml
```

次のように、グループごとに `username` と `token` が出ます。

```yaml
gitlab_deploy_tokens:
  automation:                         # グループの名前
    username: "gitlab+deploy-token-1"
    token: "（トークンの値）"
```

このファイルには秘密の値が入っています。D-2 で値を写したあとも F の後始末まで残し、F で消します。

## D. aap-config を移行先の GitLab に置く

D の作業は、移行先の管理サーバーと、移行先の GitLab の画面で行います。

### D-1. 置き換えの表を確かめ、書き込む

`~/migration/aap-config/env/target/mapping.yml` を開き、C-1 の一覧の `aap-config/env/target/mapping.yml` の項目を片付けます。

| 項目 | すること | 書き換えるときの例 |
|---|---|---|
| `scm_urls` | 移行元の GitLab の URL が、移行先の URL に置き換わっていることを確かめる。`#` で始まる行（移行元の GitLab 以外のリポジトリ）は、移行先で URL が変わるときだけ、`#` を外して右側を書き換える | なし |
| `execution_environment_images` | 右側のイメージを、移行先の AAP が取得できるかを確かめる。取得できる場所が違うなら、右側を書き換える | `"registry.redhat.io/…/ee-minimal-rhel8:latest": "registry.example.com/ee-minimal-rhel8:latest"` |
| `instance_groups` | 右側のインスタンスグループが、移行先の AAP にあるかを確かめる。名前が違うなら右側を書き換える。ないなら、移行先の AAP の担当者に作ってもらう。`{}` のときは何もしない | `"gpu-nodes": "gpu"` |
| `credential_inputs` | 認証情報ごとに、コメントに書かれたグループの、プロジェクト用デプロイトークンの `username`（C-5）を書く | `username: "gitlab+deploy-token-1"` |
| `aap_credential_default_owner` | 組織に属さない認証情報の持ち主。`user: admin` の `admin` を、移行先の AAP にあるユーザー名に書き換える（チームなら `team: チーム名`、組織なら `organization: 組織名` と書く） | `user: aap-admin` |

> **確認が必要**: 実行環境のイメージを移行先のレジストリに置くかどうかは、移行先の AAP の担当者に確かめてください。

### D-2. 秘密の値を入れて、暗号化する

暗号化していないファイルを作らないよう、ひな形を先に暗号化してから、暗号化したまま編集します。

```
cd ~/migration/aap-config/env/target
cp vault_template.yml vault.enc.yml
ansible-vault encrypt vault.enc.yml        # Vault のパスワードを決めて 2 回入力する
ansible-vault edit vault.enc.yml           # Vault のパスワードを入力すると、エディターで開く
```

エディターで、空の `""` に、移行先で使う値を書きます。

- 認証情報のパスワードやトークン（移行元と同じ値である必要はありません）
- C-1 の一覧で「デプロイトークンを入れる」とされた認証情報の `password` には、そのグループのプロジェクト用デプロイトークンの `token`（C-5）を書く
- Authentication Method の `BIND_PASSWORD` など

書き方の例は、aapstats の README の「秘密の値」にあります。保存してエディターを閉じたら、空の値が残っていないことを確かめます。

```
ansible-vault view vault.enc.yml | grep -n '""'     # 何も出なければよい
head -1 vault.enc.yml                                # $ANSIBLE_VAULT;1.1;AES256 と出る
ls -a                                                # vault.yml や .swp で終わるファイルがないこと
```

Vault のパスワードは、E-2 で AAP に登録します。保管先に写してください。

### D-3. 移行先の GitLab に、aap-config のプロジェクトを作る

移行先の GitLab の画面で作ります。

1. aap-config を置くグループを開き、「New project」→「Create blank project」を選ぶ
2. 「Project name」に `aap-config` と入力する
3. 「Visibility Level」は「Private」にする
4. 「Initialize repository with a README」のチェックを外す
5. 「Create project」を押す

> **確認が必要**: aap-config を置くグループは、移行先の運用に合わせて決めてください。aap-config には暗号化した秘密の値が入るので、見られる人を AAP の管理者に限ります。

### D-4. aap-config を push する

```
cd ~/migration/aap-config
git init -b main
git add -A
git status --short env/                    # env/target/vault.enc.yml があり、vault.yml がないことを確かめる
git -c user.name="<作業者の名前>" -c user.email="<作業者のメールアドレス>" commit -q -m "移行（aapstats bundle）"
git remote add origin <移行先の GitLab>/<グループ>/aap-config.git
git push -u origin main
```

`git push` でユーザー名とパスワードを聞かれたら、ユーザー名に移行先の GitLab の管理者のユーザー名、パスワードに移行先の GitLab の管理者のトークンを入力します。

期待する結果: 移行先の GitLab の画面で aap-config を開くと、`playbooks/`、`objects/`、`env/` が見える。

### D-5. aap-config 用デプロイトークンを作る

AAP が aap-config のリポジトリを読むためのトークンです。移行先の GitLab の画面で作ります。

1. aap-config のプロジェクトを開き、「Settings」→「Repository」→「Deploy tokens」を開く
2. 「Add token」を押し、「Name」に `aap-config-read` と入力し、「Scopes」の `read_repository` にだけチェックを付ける
3. 「Create deploy token」を押す
4. 表示された「Username」と「Token」を保管先に写す（Token はこの画面でしか表示されない）

### D-6. 値を直して push し直すとき

E-6 で値の不足を指摘されたときなど、aap-config の値を直すときは、次のとおりにします。

```
cd ~/migration/aap-config
vi env/target/mapping.yml                         # 秘密でない値を直すとき
ansible-vault edit env/target/vault.enc.yml       # 秘密の値を直すとき
git add -A
git -c user.name="<作業者の名前>" -c user.email="<作業者のメールアドレス>" commit -q -m "移行先の値を直す"
git push
```

push したら、E-6 の「Launch」をもう一度押します。プロジェクトは「Launch」のたびに最新の内容を読みます（E-4 の「Update revision on launch」）。

## E. 移行先の AAP に移す

E の作業は、移行先の AAP の画面で行います。aap-config をジョブとして流すために、最小限の設定を手で作ります。画面の名前は AAP 2.6 のものです。

### E-1. 組織を確かめる

この手順で作る設定は、すべて組織 `Default` に作ります。移行先の AAP に `Default` がない場合は、ある組織に読み替えます。

### E-2. 認証情報を 3 つ作る

「Automation Execution」→「Infrastructure」→「Credentials」→「Create credential」で、次の 3 つを作ります。「Organization」は、どれも `Default` を選びます。

| Name | Credential type | 入力する値 |
|---|---|---|
| `aap-config-gitlab` | Source Control | Username と Password（または Token）に、aap-config 用デプロイトークン（D-5）の Username と Token |
| `aap-config-aap` | Red Hat Ansible Automation Platform | 「Red Hat Ansible Automation Platform」の欄に移行先の AAP の URL、「OAuth Token」に移行先の AAP のトークン（A-3）、「Verify SSL」にチェック |
| `aap-config-vault` | Vault | 「Vault Password」に、Vault のパスワード（D-2） |

### E-3. インベントリを作る

1. 「Automation Execution」→「Infrastructure」→「Inventories」→「Create inventory」→「Create inventory」を選ぶ
2. 「Name」に `aap-config-localhost`、「Organization」に `Default` を入れて保存する
3. 作ったインベントリの「Hosts」タブ →「Create host」で、「Name」に `localhost`、「Variables」に次の 2 行を入れて保存する

```yaml
ansible_connection: local
ansible_python_interpreter: "{{ ansible_playbook_python }}"
```

### E-4. プロジェクトを作る

1. 「Automation Execution」→「Projects」→「Create project」を選ぶ
2. 次のとおり入れて保存する

| 項目 | 値 |
|---|---|
| Name | `aap-config` |
| Organization | `Default` |
| Source control type | Git |
| Source control URL | `<移行先の GitLab>/<グループ>/aap-config.git` |
| Source control branch/tag/commit | `main` |
| Source control credential | `aap-config-gitlab` |
| Options | 「Update revision on launch」にチェック |

期待する結果: プロジェクトの一覧で、`aap-config` の「Status」が「Success」になる。

### E-5. ジョブテンプレートを作る

1. 「Automation Execution」→「Templates」→「Create template」→「Create job template」を選ぶ
2. 次のとおり入れて保存する

| 項目 | 値 |
|---|---|
| Name | `aap-config-apply` |
| Inventory | `aap-config-localhost` |
| Project | `aap-config` |
| Playbook | `playbooks/apply.yml` |
| Credentials | `aap-config-aap` と `aap-config-vault`（「Red Hat Ansible Automation Platform」と「Vault」の種類から 1 つずつ選ぶ） |
| Extra variables | `aap_env: target` |
| Execution environment | 空のまま（移行先の既定の実行環境を使う） |

> **確認が必要**: 移行先の既定の実行環境に、`ansible.controller` と `ansible.platform` のコレクションが入っている必要があります。検証環境の AAP 2.6 の既定の実行環境（Default execution environment）では動きました。E-6 で「couldn't resolve module/action 'ansible.controller...'」と出たら、これらが入った実行環境を選び直してください。

### E-6. aap-config を流す

ジョブテンプレート `aap-config-apply` の「Launch」を押します。

期待する結果: ジョブの「Status」が「Success」。出力の最後の `PLAY RECAP` の行が `failed=0`。

- 出力の中で「空の値が残っていないか確かめる」が失敗したときは、「値が空です:」のあとに、値の足りない項目（例: 「gitlab-src の username」）が出ます。`username` のような秘密でない値は `mapping.yml` の `credential_inputs` に、`password` のような秘密の値は `vault.enc.yml` に入れて、D-6 のとおり push し直します。
- 何度流してもかまいません。2 回目以降は、変更がないリソースは `ok` になります。

### E-7. 移行先の AAP で、移行の結果を確かめる

| 確かめること | 場所 | 期待する結果 |
|---|---|---|
| ジョブテンプレートなど | 「Templates」ほか | `~/migration/plan_当日.txt` の「移行するリソース」の表にあるものが、同じ名前ですべてある |
| プロジェクトの同期 | 「Projects」 | 移行したプロジェクトの「Status」がすべて「Success」 |
| インベントリのホスト | 「Inventories」 | インベントリソースのあるインベントリにも、ホストが入っている（aap-config がインベントリソースを同期する）。入っていないときは、そのインベントリの「Sources」タブで、ソースの「Sync」を押す |
| 主なジョブの実行 | 「Templates」から「Launch」 | 利用者と決めた主なジョブテンプレートが成功する（実際のサーバーに変更を加えるものは、利用者と相談して選ぶ） |
| サーベイのパスワード | B-3 でメモしたもの | 移行先の画面で既定値を入れ直す |

### E-8. 移行先の設定が定義どおりかを確かめる（任意）

移行したあとに、移行先の AAP の設定が、aap-config の定義（書き出したファイル）と同じになっているかを確かめたいときに行います。ジョブテンプレート `aap-config-apply` を「Check」（チェックモード）で流すと、移行先には何も変更を加えずに、定義と違う項目があるリソースだけが `changed` になります。

1. 「Templates」で `aap-config-apply` の「Edit template」を押し、「Job type」を「Check」にして保存する
2. 「Launch」を押す
3. 終わったら、「Job type」を「Run」に戻して保存する

期待する結果: ジョブの「Status」が「Success」。出力の中で `changed:` の行が出るのが、次の 2 つのタスクだけ。

- 「ワークフロー」: ワークフローのノードは、流すたびに消して作り直すため、定義と同じでも `changed` になります
- 「Authentication Method」: 秘密の値（LDAP のパスワードなど）を比べられないため、定義と同じでも `changed` になります

検証環境では、移行した直後にこの手順で流し、上の 2 つのタスクだけが `changed` になることを確かめました。また、移行したあとにジョブテンプレートの説明を画面で変えると、そのテンプレートだけが `changed` になり、移行先の設定は変わらないことも確かめました。

ほかのタスクに `changed:` の行があれば、そのリソースは、移行先の設定が定義と違います。`(item=hello)` のように、行の末尾にリソースの名前が出ます（どの項目が違うかは出ません）。移行したあとに画面で変更したものか、定義と違う状態で作られたものです。移行先の画面で設定を確かめ、定義のほうを正とするときは、手順 3 で「Run」に戻したジョブテンプレートの「Launch」を、もう一度押します。

「Status」が「Failed」になったときは、出力の中で `fatal:` の行を探します。移行先から消されたリソースや、名前を変えられたリソースがあると、それを使うリソースのタスクで、名前を引けずに失敗します。

- 認証情報は、秘密の値を画面に出さないため、名前の代わりに `(item=None)` と出ます。秘密の値だけの違いは `changed` になりません
- インベントリソースの同期は、チェックモードでは行いません

## F. 後始末

[移行のチェックリスト](migration-checklist.md)の「5. 移行のあと」に沿って行います。この手順書で作ったものは、次のとおり片付けます。

**移行先の管理サーバー**

1. `~/migration/gitlab-config/output/notices_target_<日時>/` の案内を、各ユーザーに 1 人ずつ渡します。
2. 渡し終えたら、次のコマンドで消します。`aap-config` は、移行先の GitLab に push 済みなので消してかまいません。

```
unset GITLAB_TOKEN
rm -rf ~/migration/gitlab-config ~/migration/aap-config
rm -f ~/migration/bundle.tar.gz ~/migration/bundle.tar.gz.sha256 ~/migration/manifest.yml ~/migration/plan_当日.txt ~/migration/gitlab-apply.log
ls -a ~/migration                          # 何も残っていないこと
```

**移行先の GitLab（画面）**

- 移行先の GitLab の管理者のトークンを失効させます（右上のアイコン →「Edit profile」→「Access tokens」→ 該当するトークンの「Revoke」）。

**移行元の作業サーバー**

```
cd ~/migration
rm -rf export gitlab bundle
rm -f bundle.tar.gz bundle.tar.gz.sha256 plan_当日.txt
```

判断シート（`判断シート.csv`、`判断シート_当日.csv`、`判断シート_当日_確認.csv`）は、判断の記録として残します。

**運ぶのに使った USB メモリなどの媒体や共有ファイルサーバー**

- `bundle.tar.gz` と `bundle.tar.gz.sha256` を消します。

aap-config のリポジトリは、移行先の GitLab に残します。移行したあとは、aap-config の `objects/` を直して push し、ジョブテンプレート `aap-config-apply` を流すことで、AAP のリソースを追加・変更できます。

## うまくいかないとき

| 症状 | 原因と対処 |
|---|---|
| A-1 で接続のエラーが出る、または `user_role` が「一般ユーザー」 | 設定ファイルの接続先か、移行元の AAP のトークンの誤り、またはトークンのユーザーの権限不足。aapstats の README の「導入」を見直す |
| A-2 で ansible が 2.14 より古い、または curl の結果が 200 以外（`000` は接続できない、証明書のエラーは信頼する CA の不足） | 移行先の管理サーバーの担当者に相談する |
| B-2 の plan で「AAP のインストール時に作られたと思われる」というエラーが出た | 移行するものの中に、AAP をインストールしたときに作られ、aapstats がまだ扱いを決めていないものがある。移行すると、移行先にある同じ名前のものを上書きするおそれがある。作業を止め、エラーの行に出た種類と名前を、移行の責任者に伝える。移行の責任者が aapstats の開発者と扱いを決め、aapstats を直したあとで、B-2 からやり直す |
| B-2 の plan で「カスタムロール（組み込みでないロールの定義）を使っている」というエラーが出た | 移行するチームのロールに、お客様が作ったロールを使っている。aapstats はこのロールを移行しない。移行先の AAP の画面で、同じ名前と同じ権限のロールを作る。作ったら、B-2 の plan と B-3 の export に `--allow-custom-roles` を付けて、やり直す |
| C-1 の `sha256sum -c` で `FAILED` と出た | 運ぶ途中で `bundle.tar.gz` が壊れたか、コピーが途中で切れた。展開せずに、移行元の作業サーバーにある `bundle.tar.gz` と `bundle.tar.gz.sha256` を、もう一度コピーして運び直す |
| C-3 で、「共通のリポジトリを調べる」のところで止まった（`404`） | 移行先の GitLab に、共通の CI のリポジトリ（`settings.yml` の `gitlab_ci_templates_project`）がない。B-4 で `--project <共通の CI のリポジトリ>` を付け忘れたか、`gitlab_ci_templates_project` のパスが、移行したリポジトリのパスと違う。パスが違うときは、C-2 で直す。付け忘れたときは、移行元の作業サーバーで B-4 から B-7 をやり直して運び直すか、移行先の GitLab にリポジトリを作り、そのパスを `gitlab_ci_templates_project` に書く。そのあと、C-3 の `ansible-playbook` のコマンドをもう一度実行する（すでに作ったものは作り直さない） |
| C-3 で、インポートのやり直しを繰り返したあと、失敗して止まった | GitLab 全体の設定が行き渡らなかった（やり直しは既定で 10 回まで）。数分待ってから、C-3 の `ansible-playbook` のコマンドをもう一度実行する |
| C-4 で「すでにあるため取り込まない」になった | 移行先に同じパスのプロジェクトがすでにある。移行先の GitLab の画面でそのプロジェクトを開き、作成日時と中身を確かめる。準備のときに流してできたものだと確かめられたときだけ、「Settings」→「General」→「Advanced」→「Delete project」で削除し、C-3 をもう一度実行する。移行先で以前から使われているプロジェクトだったときは、削除せず、作業を止めて関係者に相談する |
| C-4 で「git bundle でコードだけを移した」になった | ログの「インポートの結果」に理由が出る。Merge Request などを移す必要があるなら、関係者と相談する |
| E-4 のプロジェクトの同期が失敗した | aap-config 用デプロイトークン（D-5）の入力違いか、Source control URL の誤り。`aap-config-gitlab` の値と、URL を確かめる |
| E-6 で「Decryption failed」と出た | `aap-config-vault` の Vault のパスワードが、D-2 で決めたものと違う |
| E-6 で「空の値が残っていないか確かめる」が失敗した | E-6 の説明のとおり、表示された項目の値を入れて push し直し、もう一度流す |
| E-6 で、「プロジェクト」（`07_projects.yml`）のタスクで同期が失敗した | `mapping.yml` の `credential_inputs` の `username`、または `vault.enc.yml` の `password` に入れたプロジェクト用デプロイトークン（C-5）が違う。D-6 のとおり直す |
| E-6 で、「ジョブテンプレート」（`12_job_templates.yml`）のタスクが「Playbook not found」で失敗した | プロジェクトの同期が終わっていない。「Projects」で同期の状態を確かめ、成功してからもう一度流す |
| E-6 で「couldn't resolve module/action」と出た | 実行環境にコレクションがない。E-5 の「確認が必要」を見る |
