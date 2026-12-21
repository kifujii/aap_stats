# aapstats

Ansible Automation Platform（AAP）を移行するときに、何を移すかを決め、移すものを移行先で作り直せる形で書き出すツールです。AAP の API から、リソースの一覧、依存関係、ジョブの実行状況を取得し、人が判断するための判断シートを作ります。判断が決まったら、移行するリソースの定義を YAML に書き出します。GitLab も移す場合は、移行元の GitLab の定義とプロジェクトも書き出します。

AAP と GitLab のデータは変更しません。AAP には読み取り（GET）だけを行います。GitLab に対しては、`gitlab-export` がプロジェクトのエクスポートのファイルを作る操作を行うだけです。

## このツールでできること

**こんなときに使います**

- AAP を移行する前に、使われているリソースと使われていないリソースを洗い出し、移すものを決めたいとき
- テンプレートを移すときに、一緒に移す必要があるもの（プロジェクト、インベントリ、認証情報など）を知りたいとき
- ジョブの実行回数、成功率、実行時間を、テンプレートごとや月ごとに集計したいとき
- 移すと決めたリソースを、移行先の AAP で作り直すための定義に書き出したいとき
- AAP が使う GitLab も一緒に移すため、ユーザー、グループ、プロジェクトを書き出したいとき
- 書き出したものを、移行先でそのまま流せる形（gitlab-config と aap-config）に組み立てたいとき

**機能の一覧**

各コマンドの節に、検証環境で実行した結果の例を載せています（「結果の例」を開くと表示されます）。

| やりたいこと | コマンド | 結果 | 接続先 |
|---|---|---|---|
| 接続を確かめ、規模をつかむ | [info](#info) | 接続先とバージョン、リソースの種類ごとの件数、ジョブ履歴が残っている期間、履歴の削除設定 | AAP |
| リソースを一覧で見る。使われていないものを探す | [list](#list) | リソースの一覧（参照先は名前で表示）。絞り込みで、長く実行されていないテンプレートや、どこからも使われていない認証情報などを探せる | AAP |
| テンプレートを移すときに、一緒に要るものを知る | [deps](#deps) | テンプレートが依存するリソースの木と一覧 | AAP |
| ジョブの実行状況を集計する | [sync](#sync) → [stats](#stats) | `sync` でジョブ履歴を手元に保存し、`stats` でテンプレートごとの実行回数、成功率、実行時間などを集計する | `sync`: AAP、`stats`: なし |
| 移すかどうかを、人が判断する | [report](#report) | 判断シート（CSV）。リソースごとに、判断の材料（最終実行日時、実行回数、使っているもの）と、ツールの提案が付く | AAP |
| 判断に漏れや矛盾がないかを確かめる | [plan](#plan) | 移行するリソースの一覧と、移行する理由。判断の漏れや矛盾があれば、その一覧 | AAP |
| 移行先で作り直す定義を書き出す | [export](#export) | 移行するリソースの YAML（AAP のモジュールの引数の形）。秘密の値は書き出さず、Vault の変数で参照する | AAP |
| GitLab を移す準備をする | [gitlab-export](#gitlab-export) | ユーザー、グループ、プロジェクトの定義と、プロジェクトのファイル（エクスポートと git bundle） | GitLab |
| 移行先に運ぶものを組み立てる | [bundle](#bundle) | 書き出したものを入れた gitlab-config と aap-config のディレクトリと、移行先で確かめること・書き込むことの一覧 | なし |

**移行の流れ**

```
移行元の側                                                     移行先の側
──────────────────────────────────────────────────────────────────────────────────
info / list / deps / sync・stats   現状を調べる
        ↓
report          判断シートを出す → 人が判断を書き込む
        ↓
plan            判断の漏れと矛盾を確かめる（問題がなくなるまで、判断シートを直してくり返す）
        ↓
export          移行するリソースを YAML に書き出す
gitlab-export   GitLab の定義とプロジェクトを書き出す
        ↓
bundle          gitlab-config と aap-config を組み立てる ──→ USB メモリや共有ファイルサーバーを介してコピーする
                                                             ↓
                                                  gitlab-config（移行先の管理サーバーの ansible-core）が GitLab に作る
                                                  aap-config（移行先の GitLab に置き、AAP のジョブとして流す）が AAP に作る
```

移行先で定義を適用する playbook（gitlab-config、aap-config）の雛形は、このツールの `aapstats/templates/` にあります。`bundle` が、書き出したものを雛形に入れて組み立てます。

移行の資料は次の 2 つです。移行の作業を始める前に、まずこちらを確かめてください。

| 資料 | 内容 |
|---|---|
| **[移行のチェックリスト](docs/migration-checklist.md)** | 移行の前に関係者と調整することと、時期ごとの作業の一覧 |
| **[移行の手順書](docs/migration-runbook.md)** | 移行の当日に、どのサーバーで、どのコマンドを実行し、何を確かめるか |

要件は [requirements.md](requirements.md) にまとめています。

## 前提条件

| 項目 | 条件 |
|---|---|
| 実行する場所 | Linux のサーバー。移行元の AAP に HTTPS で接続できること。`gitlab-export` を使う場合は、移行元の GitLab にも HTTPS で接続できること |
| インターネット | 不要。資材は zip で持ち込み、pip でのインストールも行わない |
| Python | 3.9 以上と `requests`（RHEL では多くの場合、最初から入っている）。`rich` があれば表の表示に使う（任意） |
| git | `gitlab-export` で git bundle を作る場合だけ必要 |
| AAP | AAP 2.5 以降（Gateway 経由の API）。AAP 2.4 以前の API の構成にも対応し、どちらかを自動で判別する。動作は AAP 2.5 で確かめている |
| AAP のトークン | Read スコープのトークン。このツール専用のユーザーを作り、システム監査者（System Auditor）の権限を付けることを勧める（「[3. AAP でトークンを作る](#3-aap-でトークンを作る)」） |
| 移行先の作業 | gitlab-config は、移行先の管理サーバーの ansible-core 2.14 以降と curl、git で流す。aap-config は、移行先の GitLab に置き、移行先の AAP のジョブとして流す（[移行の手順書](docs/migration-runbook.md)） |
| GitLab のトークン | `gitlab-export` を使う場合だけ必要。GitLab の管理者のトークン（スコープ `api`、`read_repository`）。ユーザーのメールアドレスを読むことと、プロジェクトのエクスポートに、管理者の権限が要るため |
| root 権限 | なくても使える。`/opt` や `/etc` に置けない場合は、自分のホームに置く（「[root 権限がない場合はホームに置く](#root-権限がない場合はホームに置く)」） |

## 目次

**はじめに**

- [このツールでできること](#このツールでできること) / [前提条件](#前提条件) / [移行のチェックリスト](docs/migration-checklist.md) / [移行の手順書](docs/migration-runbook.md)

**導入（管理者が 1 回だけ行う）**

- [置き場所の全体像](#置き場所の全体像)（[設定ファイルを探す順番](#設定ファイルを探す順番) / [プロファイルの選び方](#プロファイルの選び方)）
- [1. 動作環境を確かめる](#1-動作環境を確かめる)
- [2. 資材を置く](#2-資材を置く)
- [3. AAP でトークンを作る](#3-aap-でトークンを作る)
- [4. 設定ファイルを置く](#4-設定ファイルを置く)
- [5. トークンを保存する](#5-トークンを保存する)

**利用の準備（各ユーザーが行う）**

- [6. 共通の設定を指定して実行する](#6-共通の設定を指定して実行する)

**コマンドの使い方**

- [共通のオプション](#共通のオプション)
- 現状を調べる: [info](#info) / [list](#list)（[絞り込み](#絞り込み)） / [deps](#deps) / [sync](#sync) / [stats](#stats)（[ワークフローを集計する](#ワークフローを集計する)）
- 移行を判断する: [report](#report) / [plan](#plan)（[移行するときに名前や組織を直す（修正シート）](#移行するときに名前や組織を直す修正シート) / [移行しないで、移行先で手で作る](#移行しないで移行先で手で作る)）
- 書き出す: [export](#export) / [gitlab-export](#gitlab-export)
- 組み立てる: [bundle](#bundle)

**任意の設定**（中身は折りたたんでいます）

- [root 権限がない場合はホームに置く](#root-権限がない場合はホームに置く)
- [グループでトークンを読めるユーザーを絞る](#グループでトークンを読めるユーザーを絞る)
- [エイリアスでどこからでも実行する](#エイリアスでどこからでも実行する)
- [cron で定期実行する](#cron-で定期実行する)
- [資材を更新する](#資材を更新する)
- [設定ファイルに書ける項目](#設定ファイルに書ける項目)
- [環境変数で指定する](#環境変数で指定する)

**その他**

- [テスト](#テスト)

## 導入（管理者が 1 回だけ行う）

### 置き場所の全体像

このツールは、Linux サーバーの各ユーザーが使う前提です。資材、接続先の設定、AAP のトークンはサーバーに 1 つだけ置き、全ユーザーで共有します。手元に保存するジョブ履歴（`sync` で作る SQLite）は、ユーザーごとに作られます。

| もの | 置き場所 | 持ち主 |
|---|---|---|
| 資材 | `/opt/aapstats` | 全ユーザーで共有 |
| 設定ファイル | `/etc/aapstats/config.ini` | 全ユーザーで共有 |
| AAP のトークン | `/etc/aapstats/<プロファイル名>.token` | 全ユーザーで共有 |
| ジョブ履歴 | `~/.local/share/aapstats/<プロファイル名>.sqlite` | ユーザーごと |

置き場所は変えられます。以降は上の表の場所で説明します。

#### 設定ファイルを探す順番

ツールは、設定ファイルを次の順で探し、最初に見つかったものを使います。

1. `--config` オプションで指定した場所
2. 環境変数 `AAPSTATS_CONFIG` で指定した場所
3. どちらもなければ、実行したユーザーの `~/.config/aapstats/config.ini`

導入手順では、2 の `AAPSTATS_CONFIG` で `/etc/aapstats/config.ini` を指定し、全ユーザーで同じ設定を使います（手順 6）。

root 権限がなく、`/etc` や `/opt` にディレクトリを作れない場合は、3 の既定の場所を使います。資材、設定、トークン、履歴をすべて自分のホームに置けば、root 権限なしで使えます。手順は「[root 権限がない場合はホームに置く](#root-権限がない場合はホームに置く)」にあります。

#### プロファイルの選び方

設定ファイルには、接続先ごとに「プロファイル」を書きます。`[source]` や `[target]` の部分がプロファイルの名前です。どのプロファイルを使うかは、`--profile` で指定します。

```
python3 -m aapstats --profile source info     # [source] の接続先を使う
python3 -m aapstats --profile target info     # [target] の接続先を使う
```

<details>
<summary>--profile を省略したとき、ジョブ履歴のファイル名、同じ AAP を 2 つのプロファイルに書いたとき</summary>

**`--profile` を省略したとき**

`[default]` という名前のプロファイルを使います。`[default]` がなければ、登録済みのプロファイルを示すエラーになります。

```
エラー: プロファイルが指定されていません。--profile で次のいずれかを指定してください: source, target
```

よく使う AAP のプロファイルを `[default]` という名前にしておくと、`--profile` を省略できます。たとえば移行元をよく使うなら、次のように書きます。

```
[default]
# 移行元（--profile を省略したときに使う）
host = https://aap-source.example.com
token_file = /etc/aapstats/source.token

[target]
# 移行先（--profile target で使う）
host = https://aap-target.example.com
token_file = /etc/aapstats/target.token
```

大文字の `[DEFAULT]` でも省略できますが、勧めません。大文字の `[DEFAULT]` に書いた値は、ほかのすべてのプロファイルに引き継がれるためです。たとえば `[DEFAULT]` に移行元の `host` を書き、`[target]` に `host` を書き忘れると、`--profile target` を指定しても移行元につながってしまいます。

**ジョブ履歴のファイル名**

`sync` で保存するジョブ履歴のファイル名は、プロファイルの名前で決まります。

| 指定のしかた | ファイル名 |
|---|---|
| `--profile source` | `source.sqlite` |
| `--profile` を省略して `[default]` を使った | `default.sqlite` |
| プロファイルを使わず、環境変数 `AAP_HOST` で接続先を指定した | 接続先のホスト名（例: `aap-source.example.com.sqlite`） |

**同じ AAP を 2 つのプロファイルに書いたときの影響**

同じ AAP を、たとえば `[default]` と `[source]` の両方に書くと、次の影響があります。

1. **履歴が 2 つのファイルに分かれます。** `default.sqlite` と `source.sqlite` が別々に作られます。
2. **AAP への負荷と取得時間が 2 倍になります。** それぞれのプロファイルで `sync` すると、同じ履歴を 2 回取得します。特に初回は残っている履歴をすべて取得するため、影響が大きくなります。手元のディスクの使用量も 2 倍になります。
3. **`stats` の結果が、使ったプロファイルによって変わります。** cron で一方のプロファイルだけ `sync` していると、もう一方は古い履歴のまま集計されます。どの時点の履歴で集計したかは、`stats` の冒頭の「集計の条件」にある `last_sync`（最終取得日時）で確かめられます。

`list`、`deps`、`report`、`info` は、毎回 AAP から取得するため、この影響は受けません。

同じ AAP は、1 つのプロファイルにだけ書いてください。`--profile` を省略したい場合は、その AAP のプロファイルの名前を `[default]` にします。

</details>

### 1. 動作環境を確かめる

- Python 3.9 以上
- `requests`（必須）
- `rich`（任意。入っていれば表の表示に使います）

インターネットにつながらない環境を前提に、pip でのインストールは使いません。`requests` が入っているかは、次のコマンドで確かめます。

```
python3 -c 'import requests; print(requests.__version__)'
```

RHEL では `subscription-manager` が `requests` に依存しているため、多くの場合は最初から入っています。入っていなければ、社内のリポジトリ（Satellite など）から `sudo dnf install python3-requests` で入れます。

### 2. 資材を置く

インターネットにつながる端末で、GitHub のリポジトリの画面から「Code」→「Download ZIP」を選び、`aap_stats-main.zip` をダウンロードします。このファイルを、許可された方法で閉域の環境へ持ち込みます。

閉域の環境で展開します。root 権限がなく `/opt` に置けない場合は、「[root 権限がない場合はホームに置く](#root-権限がない場合はホームに置く)」の手順を使います。zip の中には `aap_stats-main` というディレクトリが入っているので、展開してから名前を `aapstats` に変えます。

```
sudo unzip -q aap_stats-main.zip -d /opt
sudo mv /opt/aap_stats-main /opt/aapstats
ls /opt/aapstats        # README.md、aapstats、config.ini.example などがあれば成功
```

<details>
<summary>unzip コマンドがない場合</summary>

Python の標準機能で展開できます。

```
sudo python3 -m zipfile -e aap_stats-main.zip /opt
sudo mv /opt/aap_stats-main /opt/aapstats
```

</details>

### 3. AAP でトークンを作る

このツール専用のユーザーを AAP に作り、システム監査者（System Auditor）の権限を付けます。そのユーザーで、Read スコープのトークンを作ります。

<details>
<summary>admin のトークンを勧めない理由</summary>

admin のトークンを使うこともできますが、次の 2 つの理由から勧めません。

- admin のトークンは、Read スコープでも admin が見られるものをすべて読めます。トークンのファイルを読める Linux ユーザー全員が、その範囲を読めることになります。
- 専用のユーザーにしておくと、AAP の操作の記録で、このツールからのアクセスだと見分けられます。

</details>

### 4. 設定ファイルを置く

root 権限がなく `/etc` にディレクトリを作れない場合は、手順 4〜6 の代わりに「[root 権限がない場合はホームに置く](#root-権限がない場合はホームに置く)」の手順を使います。

```
sudo install -d -m 755 /etc/aapstats
sudo install -m 644 /opt/aapstats/config.ini.example /etc/aapstats/config.ini
sudo vi /etc/aapstats/config.ini
```

`host` に接続先を、`token_file` にトークンのファイルを書きます。`token_file` は必ず絶対パスで書いてください。`~` で書くと、コマンドを実行したユーザーのホームディレクトリと解釈され、ユーザーごとに別の場所を探してしまいます。

```
[source]
host = https://aap-source.example.com
token_file = /etc/aapstats/source.token
```

プロファイルの名前を `[default]` にすると、`--profile` を省略できます（「[プロファイルの選び方](#プロファイルの選び方)」）。

この手順では、設定ファイルとトークンを、サーバーにログインできる全ユーザーが読めるようにします。ツールを使うユーザーだけに絞りたい場合は、手順 4 と 5 の代わりに「[グループでトークンを読めるユーザーを絞る](#グループでトークンを読めるユーザーを絞る)」のコマンドを使います。

### 5. トークンを保存する

最初に空のファイルを作り、そこへ書き込みます。`read -rs` で入力した値は画面に表示されず、シェルの履歴にも残りません。

```
sudo install -m 644 /dev/null /etc/aapstats/source.token
read -rs AAPTOK && printf '%s' "$AAPTOK" | sudo tee /etc/aapstats/source.token > /dev/null && unset AAPTOK
```

移行先（`[target]`）も使う場合は、同じ手順で `target.token` を作ります。

## 利用の準備（各ユーザーが行う）

### 6. 共通の設定を指定して実行する

共通の設定ファイルの場所を、環境変数 `AAPSTATS_CONFIG` で指定します。

```
echo "export AAPSTATS_CONFIG=/etc/aapstats/config.ini" >> ~/.bashrc
source ~/.bashrc
```

このツールはインストールせずに使うため、**資材のディレクトリに入ってから実行します。** 別のディレクトリで実行すると、`No module named aapstats` というエラーになります。

```
cd /opt/aapstats
python3 -m aapstats --profile source info
```

- `AAPSTATS_CONFIG` を設定しないと、ツールは自分のホームの `~/.config/aapstats/config.ini` を探します。
- ジョブ履歴はユーザーごとに作られます。各ユーザーが `sync` すると、そのたびに AAP から履歴を取得するため、AAP の負荷はユーザーの数だけ増えます。履歴が多い場合は、初回の `sync` に `--since` を付けて、必要な期間だけを取得してください。
- 毎回ディレクトリを移動するのが手間なら、「[エイリアスでどこからでも実行する](#エイリアスでどこからでも実行する)」を設定します。

## コマンドの使い方

以降の例は、資材のディレクトリで `python3 -m aapstats` と打つ形で書いています。エイリアスを登録した場合は、`aapstats` に読み替えてください。

```
python3 -m aapstats --profile source info
python3 -m aapstats --profile source info --format json -o info.json
python3 -m aapstats --help
```

### 共通のオプション

すべてのコマンドで使えるオプションです。サブコマンドの前にも後ろにも書けます（`--profile source list ...` と `list ... --profile source` は同じです）。

| オプション | できること |
|---|---|
| `--profile NAME` | 使うプロファイル（設定ファイルの `[NAME]`）を選ぶ。省略すると `[default]` を使う（「[プロファイルの選び方](#プロファイルの選び方)」） |
| `--format table\|csv\|json` | 出力形式を選ぶ。既定は `table`（画面表示用の表）。`csv` は BOM 付き UTF-8 で、Excel でそのまま開ける。`json` は他のツールやスクリプトに渡す用 |
| `-o PATH`、`--output PATH` | 結果をファイルに保存する。省略すると画面に出す。相対パスは、コマンドを実行したディレクトリが基準。表の形式では、長い値（エラーの理由など）を途中で切らずに、列の中で折り返して出す |
| `--lang en\|ja` | 列名の言語。既定は `en`（API の項目名）。`ja` で日本語の列名にする（`table` と `csv` だけ。`json` のキーは英語のまま） |
| `--tz ZONE` | 日時を表示するタイムゾーン。既定は `Asia/Tokyo`。日付で絞り込むときの区切りにも使う |
| `-v`、`--verbose` | 詳細ログを出す。API の URL と応答時間が分かる。ログは標準エラーに出るので、`-o` やパイプの結果には混ざらない |
| `-h`、`--help` | 使い方を表示する。`python3 -m aapstats list --help` のように、サブコマンドごとにも表示できる |

<details>
<summary>接続に関するオプション</summary>

ふだんは設定ファイルに書いておき、一時的に変えたいときにコマンドで指定します。コマンドで指定した値は、設定ファイルと環境変数より優先します。

| オプション | できること | 既定 |
|---|---|---|
| `--config PATH` | 使う設定ファイルを指定する（「[設定ファイルを探す順番](#設定ファイルを探す順番)」） | `~/.config/aapstats/config.ini` |
| `--host URL` | 接続先の URL を指定する。トークンは設定ファイルか環境変数から読む | 設定ファイルの `host` |
| `--insecure` | 証明書の検証をしない。自己署名の証明書で一時的に試すとき用 | 検証する |
| `--ca-file PATH` | 社内 CA の証明書ファイルを指定する。証明書の検証は行ったまま、社内 CA を信頼する | なし |
| `--api-version auto\|gateway\|legacy` | API の構成。`auto` は自動で判別する。判別できないときに、`gateway`（AAP 2.5 以降）か `legacy`（AAP 2.4 以前）を指定する | `auto` |
| `--timeout SEC` | 1 回の問い合わせの応答を待つ秒数。接続を確立するまでは、最大 10 秒で打ち切る。最初の接続に失敗したときは再試行せず、原因（タイムアウト、名前解決の失敗、接続の拒否）を示してエラーにする | 60 |
| `--max-workers N` | 同時に送る問い合わせの数。AAP の負荷を下げたいときは小さくする | 4 |
| `--request-interval SEC` | 問い合わせの最小間隔の秒数。AAP の負荷をさらに下げたいときに使う | 0 |

</details>

<details>
<summary>バージョンと終了コード</summary>

`python3 -m aapstats --version` で、ツールのバージョンを表示します。

シェルスクリプトや cron で結果を判定できるよう、次の終了コードを返します。

| 終了コード | 意味 |
|---|---|
| 0 | 正常に終わった |
| 1 | 接続または認証のエラー（接続できない、トークンが正しくない、権限がないなど） |
| 2 | 引数や設定の誤り（存在しないプロファイル、存在しない列、日付の書き方の誤りなど） |
| 3 | 判断シートに問題がある（`plan` や `export` で、判断の漏れ、書き方の誤り、矛盾が見つかった） |
| 130 | Ctrl+C で中断した |

</details>

### info

接続先、判別したバージョン、リソースごとの件数、残っているジョブ履歴の期間、履歴の削除設定（Cleanup Job Details）を表示します。

```
python3 -m aapstats --profile source info
```

- 最初に接続を確かめるときに使います。設定やトークンに誤りがあれば、原因を示してエラーになります。
- 残っているジョブ履歴が判断の期間（既定は 90 日）より短いときは、警告を出します。

<details>
<summary>結果の例</summary>

```
$ python3 -m aapstats --profile source info
警告: 残っているジョブ履歴は 0 日分で、判定の既定値の 90 日に足りません。履歴にない期間の判定は、テンプレートの最終実行日時（last_job_run）で補います（R3-6）
■ 接続先
+--------------------+------------------------------------------+
| item               | value                                    |
+====================+==========================================+
| host               | https://aap-source.example.com      |
| profile            | source                                   |
| api_layout         | AAP 2.5 以降（Gateway 経由）（自動判別） |
| controller_version | 4.6.36                                   |
| gateway_version    | 2.5                                      |
| user               | admin                                    |
| user_role          | システム管理者                           |
| timezone           | Asia/Tokyo                               |
+--------------------+------------------------------------------+

■ リソースの件数
+------------------------+--------------------------------+-------+------------------------+
| resource               | label                          | count | note                   |
+========================+================================+=======+========================+
| organizations          | 組織                           |     2 |                        |
| job_templates          | ジョブテンプレート             |     8 |                        |
| workflow_job_templates | ワークフロージョブテンプレート |     1 |                        |
| schedules              | スケジュール                   |     6 |                        |
| projects               | プロジェクト                   |     3 |                        |
| inventories            | インベントリ                   |     4 |                        |
| credentials            | 認証情報                       |     6 |                        |
| credential_types       | カスタム認証情報タイプ         |     1 | 組み込みのタイプを除く |
| execution_environments | 実行環境                       |     4 |                        |
| teams                  | チーム                         |     1 |                        |
| authenticators         | Authentication Method          |     2 |                        |
+------------------------+--------------------------------+-------+------------------------+

■ ジョブ履歴の期間
+---------------+----------------------+-------+---------------------+---------------------+------+------+
| resource      | label                | count | oldest              | newest              | days | note |
+===============+======================+=======+=====================+=====================+======+======+
| jobs          | ジョブ実行履歴       |    12 | 2026-12-07 16:25:59 | 2026-12-07 16:27:16 |    0 |      |
| workflow_jobs | ワークフロー実行履歴 |     1 | 2026-12-07 16:26:55 | 2026-12-07 16:26:55 |    0 |      |
+---------------+----------------------+-------+---------------------+---------------------+------+------+

■ 履歴の削除設定（Cleanup Job Details）
+---------------------+----------------------+---------+----------------+---------------------+------+
| name                | schedule             | enabled | retention_days | next_run            | note |
+=====================+======================+=========+================+=====================+======+
| Cleanup Job Details | Cleanup Job Schedule | true    | 120            | 2026-12-13 14:35:15 |      |
+---------------------+----------------------+---------+----------------+---------------------+------+
```

</details>

### list

リソースの一覧を出します。参照先（プロジェクト、インベントリなど）は ID ではなく名前で表示します。

```
python3 -m aapstats --profile source list job_templates
python3 -m aapstats --profile source list credentials --wide --format csv -o credentials.csv
python3 -m aapstats --profile source list projects --columns name,scm_url,used_by_templates --lang ja
```

<details>
<summary>結果の例</summary>

```
$ python3 -m aapstats --profile source list job_templates
情報: 取得しています: job_templates, schedules, workflow_job_template_nodes
情報: 8 件（絞り込み前 8 件、API リクエスト数 4）
+----+-------------------+--------------+------------------+-----------------+----------------+---------------------+-----------------------+---------------------+-----------------+
| id | name              | organization | project          | playbook        | inventory      | credentials         | execution_environment | last_job_run        | last_job_status |
+====+===================+==============+==================+=================+================+=====================+=======================+=====================+=================+
| 16 | api-job           | Default      | aap-playbooks    | hello.yml       | local-inv      | api-cred, linux-ssh |                       | 2026-12-07 16:26:46 | successful      |
|  7 | Demo Job Template | Default      | Demo Project     | hello_world.yml | Demo Inventory | Demo Credential     |                       |                     | never updated   |
| 13 | fail-job          | Default      | aap-playbooks    | fail.yml        | local-inv      | linux-ssh           |                       | 2026-12-07 16:26:35 | failed          |
| 11 | hello             | Default      | aap-playbooks    | hello.yml       | local-inv      | linux-ssh           |                       | 2026-12-07 16:27:11 | successful      |
| 14 | legacy-job        | Default      | legacy-playbooks | legacy.yml      | local-inv      | linux-ssh           |                       |                     | never updated   |
| 17 | scm-inv-job       | Default      | aap-playbooks    | site.yml        | scm-inv        | linux-ssh           |                       | 2026-12-07 16:26:52 | successful      |
| 12 | site              | Default      | aap-playbooks    | site.yml        | local-inv      | linux-ssh           | custom-ee             | 2026-12-07 16:27:19 | successful      |
| 15 | survey-job        | Default      | aap-playbooks    | survey.yml      | local-inv      | linux-ssh           |                       | 2026-12-07 16:26:40 | successful      |
+----+-------------------+--------------+------------------+-----------------+----------------+---------------------+-----------------------+---------------------+-----------------+
```

</details>

| リソース | 主な列 |
|---|---|
| `job_templates` | プロジェクト、Playbook、インベントリ、認証情報、実行環境、最終実行日時と結果 |
| `workflow_job_templates` | ノード数、ノードが呼び出すテンプレート、最終実行日時と結果 |
| `schedules` | 対象テンプレート、有効か無効か、次回実行日時、繰り返し設定 |
| `projects` | SCM の種類と URL、ブランチ、最終同期日時、使っているテンプレートの数 |
| `inventories` | 種類、ホスト数、インベントリソース、使っているテンプレートの数 |
| `credentials` | 認証情報タイプ、テンプレート・プロジェクト・インベントリソース・組織から使われている数 |
| `execution_environments` | イメージ、テンプレート・プロジェクト・組織・インベントリソースから使われている数 |
| `organizations` | 配下の各リソースの数 |
| `teams` | メンバー数、ロールとその対象（例: `JobTemplate Execute: patch`） |
| `credential_types` | カスタム認証情報タイプの入力項目名、秘密の入力項目名、インジェクターの環境変数名、使っている認証情報の数 |
| `authenticators` | Authentication Method の種類、有効か無効か、優先順位、LDAP のサーバー URI・Bind DN・検索条件、マッピング数 |
| `authenticator_maps` | 認証のマッピング（組織・チーム・ロールへの対応と条件） |

- `--wide` ですべての列を、`--columns` で指定した列だけを出します。
- `--format json` のときは、`--columns` を指定しない限りすべての列を出します。
- 認証情報の入力値（`inputs`）は、どの形式でも出力しません。
- Authentication Method とマッピングの設定のうち、名前に PASSWORD、SECRET、TOKEN、KEY、PRIVATE を含む項目と、値が `$encrypted$` の項目は伏せます。伏せた項目の名前は `masked_keys` 列に出します。移行先で入力し直す必要がある項目です。
- AAP 2.4 以前では、Authentication Method とマッピングを Controller の LDAP 設定から作ります。追加の LDAP サーバー（1〜5）も 1 行ずつ出します。

#### 絞り込み

```
# 90 日以上実行されておらず、有効なスケジュールからもワークフローからも呼ばれていないテンプレート
python3 -m aapstats list job_templates --unused-days 90 --orphan

# 8 月以降に一度も実行されていないテンプレート（実行回数はテンプレートごとに API で数える）
python3 -m aapstats list job_templates --since 2026-08-01 --max-runs 0

# 実行回数の多い順に 10 件（降順は --sort=-列名 と = でつなぐ）
python3 -m aapstats list job_templates --columns name,run_count --sort=-run_count --limit 10

# どこからも使われていない認証情報（組み込みのものは除く）
python3 -m aapstats list credentials --unreferenced

# 認証情報 linux-ssh を使っているテンプレート（名前か ID で指定）
python3 -m aapstats list job_templates --uses-credential linux-ssh
```

| 種類 | オプション | 対象 |
|---|---|---|
| 共通 | `--org`、`--name`、`--name-regex`、`--created-before/after`、`--modified-before/after`、`--sort`、`--limit` | すべて |
| 利用状況 | `--unused-days`、`--never-run`、`--last-status`、`--min-runs`、`--max-runs`、`--since` | テンプレート |
| 参照関係 | `--orphan`、`--no-schedule` | テンプレート |
| 参照関係 | `--unreferenced` | プロジェクト、インベントリ、認証情報、実行環境 |
| 逆引き | `--uses-project`、`--uses-inventory`、`--uses-credential`、`--uses-ee` | テンプレート |

- 複数の条件を指定したときは、すべてを満たすものを出します。
- `--unused-days` は、テンプレートの最終実行日時（`last_job_run`）で判定します。`last_job_run` は、古いジョブ履歴が削除されても残ります。
- `--orphan` は、**有効な**スケジュールだけを数えます。無効なスケジュールはテンプレートを起動しないためです。スケジュールが 1 つもないものは `--no-schedule` で絞り込みます。

各オプションの説明は、次の折りたたみにあります。日付は `2026-08-01` のように書きます。日付だけを書くと、`--tz`（既定: Asia/Tokyo）のその日の 0 時を指します。`2026-08-01T09:00:00` のように時刻まで書くこともできます。

<details>
<summary>共通のオプション（すべてのリソース）</summary>

**`--org NAME`**

組織の名前で絞り込みます。名前は完全に一致するものだけを出します。複数の組織を出すときは、`--org A --org B` のように繰り返します。組織に属さない認証情報（組織が空欄のもの）は出ません。`organizations`、`credential_types`、`authenticators` では使えません。

```
python3 -m aapstats list job_templates --org Default
```

**`--name TEXT`**

名前に `TEXT` を含むものを出します。大文字と小文字は区別しません。たとえば `--name NOTE` は `write-note-linux` に一致します。

```
python3 -m aapstats list job_templates --name note
```

**`--name-regex REGEX`**

名前が正規表現に一致するものを出します。名前の一部に一致すれば対象になり、大文字と小文字を区別します。名前の先頭から一致させるときは `^` を、末尾までなら `$` を付けます。

```
python3 -m aapstats list job_templates --name-regex '^write-'
```

**`--created-before DATE` / `--created-after DATE`**

作成日時で絞り込みます。`--created-before` は指定した日時**より前**、`--created-after` は指定した日時**以降**に作成されたものを出します。2 つを組み合わせると、期間を指定できます。

```
# 2026 年 11 月に作成されたもの
python3 -m aapstats list job_templates --created-after 2026-11-01 --created-before 2026-12-01
```

**`--modified-before DATE` / `--modified-after DATE`**

更新日時で絞り込みます。考え方は `--created-before` / `--created-after` と同じです。長いあいだ手が入っていないリソースを探すときに使います。

```
# 2026 年 1 月より前から更新されていないプロジェクト
python3 -m aapstats list projects --modified-before 2026-01-01
```

**`--sort COLUMN`**

指定した列で並べ替えます。指定できる列は、`--wide` で表示される列（テンプレートでは `run_count` も）です。降順にするときは、列名の前に `-` を付け、`--sort=-列名` のように `=` でつなぎます。`=` を省くと、`-` で始まる値がオプションと見なされてエラーになります。値が空のものは、昇順でも降順でも最後に並びます。

```
# 最終実行日時の新しい順
python3 -m aapstats list job_templates --sort=-last_job_run
```

**`--limit N`**

出す件数の上限です。並べ替えと絞り込みを済ませたあとで、先頭から `N` 件を出します。

```
python3 -m aapstats list job_templates --sort=-last_job_run --limit 10
```

</details>

<details>
<summary>利用状況のオプション（job_templates と workflow_job_templates）</summary>

**`--unused-days N`**

`N` 日以上実行されていないテンプレートを出します。一度も実行されていないものも含みます。判定には、テンプレートの最終実行日時（`last_job_run`）を使います。`last_job_run` は、AAP 側で古いジョブ履歴が削除されても残るため、履歴の保持期間（初期値は 120 日）より長い日数も指定できます。AAP に残っている履歴の日数より長い日数を指定すると、その旨の警告が出ます（判定は `last_job_run` で正しく行われます）。

```
python3 -m aapstats list job_templates --unused-days 90
```

**`--never-run`**

一度も実行されていないテンプレートを出します。

```
python3 -m aapstats list job_templates --never-run
```

**`--last-status STATUS`**

最後の実行結果で絞り込みます。`STATUS` には次のいずれかを指定します。

| 値 | 意味 |
|---|---|
| `successful` | 最後の実行が成功した |
| `failed` | 最後の実行が失敗した |
| `error` | 最後の実行がエラーで終わった |
| `canceled` | 最後の実行がキャンセルされた |
| `never` | 一度も実行されていない |

```
python3 -m aapstats list job_templates --last-status failed
```

**`--min-runs N` / `--max-runs N`**

期間内の実行回数で絞り込みます。`--min-runs` は `N` 回以上、`--max-runs` は `N` 回以下のものを出します。期間は `--since` で指定します。結果には `run_count`（期間内の実行回数）の列が加わります。

実行回数は、テンプレートごとに AAP の API に問い合わせて数えます。テンプレートが多いと時間がかかるため、ほかの絞り込みを先に済ませてから、残ったテンプレートだけを数えます。

```
# 8 月以降に 1 回も実行されていないテンプレート
python3 -m aapstats list job_templates --since 2026-08-01 --max-runs 0

# 8 月以降に 10 回以上実行されたテンプレート
python3 -m aapstats list job_templates --since 2026-08-01 --min-runs 10
```

**`--since DATE`**

実行回数（`run_count`）を数える期間の始まりです。指定しなければ、AAP に残っている履歴すべてで数えます。`--since` だけでは絞り込みません。`--min-runs`、`--max-runs`、`--columns run_count` と組み合わせて使います。保持期間より前の日付を指定すると、削除済みの分だけ回数が少なく出る旨の警告が出ます。

```
python3 -m aapstats list job_templates --since 2026-08-01 --columns name,run_count --sort=-run_count
```

</details>

<details>
<summary>参照関係のオプション</summary>

**`--orphan`**（job_templates と workflow_job_templates）

有効なスケジュールからも、ワークフローからも呼ばれていないテンプレートを出します。無効なスケジュールしかないものも対象です。手で実行する以外に起動される経路がないテンプレートを探すときに使います。

```
python3 -m aapstats list job_templates --unused-days 90 --orphan
```

**`--no-schedule`**（job_templates と workflow_job_templates）

スケジュールが 1 つもないテンプレートを出します。`--orphan` と違い、無効なスケジュールがあるものは対象外です。

```
python3 -m aapstats list job_templates --no-schedule
```

**`--unreferenced`**（projects、inventories、credentials、execution_environments）

どこからも使われていないリソースを出します。AAP の組み込みのリソースは除き、除いたものの名前をメッセージで知らせます。「使われている」とみなす参照は、リソースごとに次のとおりです。

| リソース | 数える参照 |
|---|---|
| `projects` | テンプレート、インベントリソース（ソースのプロジェクト）、ワークフローの同期ノード |
| `inventories` | テンプレート、ワークフローのインベントリ同期ノード |
| `credentials` | テンプレート、プロジェクト（SCM 認証情報）、インベントリソース、組織（Galaxy 認証情報） |
| `execution_environments` | テンプレート、プロジェクトの既定、組織の既定、インベントリソース |

```
python3 -m aapstats list credentials --unreferenced
```

</details>

<details>
<summary>逆引きのオプション（job_templates と workflow_job_templates）</summary>

指定したリソースを使っているテンプレートを出します。移行の対象から外そうとしているリソースを、どのテンプレートが使っているかを確かめるときに使います。

値には、リソースの名前か ID を指定します。数字だけを指定すると ID として扱います。名前は完全に一致するものだけを対象にします。

| オプション | 探すもの |
|---|---|
| `--uses-project NAME\|ID` | このプロジェクトを使うジョブテンプレート |
| `--uses-inventory NAME\|ID` | このインベントリを使うジョブテンプレートとワークフロー |
| `--uses-credential NAME\|ID` | この認証情報を割り当てたジョブテンプレート（Webhook の認証情報は対象外） |
| `--uses-ee NAME\|ID` | この実行環境を指定したジョブテンプレート（実行環境を指定せず既定で動くものは対象外） |

ワークフローは、プロジェクト、認証情報、実行環境を直接は使わないため、`workflow_job_templates` に `--uses-project`、`--uses-credential`、`--uses-ee` を指定すると 0 件になります。

```
python3 -m aapstats list job_templates --uses-credential linux-ssh
python3 -m aapstats list job_templates --uses-ee 5
```

</details>

<details>
<summary>列の選び方（--columns、--wide）</summary>

**`--columns COLS`**

出す列を、カンマ区切りで指定した順に出します。存在しない列を指定すると、使える列の一覧を示すエラーになります。

```
python3 -m aapstats list projects --columns name,scm_url,used_by_templates
```

**`--wide`**

すべての列を出します。`--format json` のときは、`--columns` を指定しない限り、もともとすべての列を出します。

```
python3 -m aapstats list credentials --wide --format csv -o credentials.csv
```

</details>

### deps

ジョブテンプレートまたはワークフローを 1 つ指定し、移行先で動かすために一緒に移行が必要なリソースを出します。

```
python3 -m aapstats deps workflow_job_template "月次パッチ適用"
python3 -m aapstats deps jt 19 --format csv -o deps.csv
```

<details>
<summary>結果の例</summary>

```
$ python3 -m aapstats --profile source deps wfjt deploy-wf
情報: 取得しています: job_templates, workflow_job_templates, workflow_job_template_nodes, schedules, projects, inventories, inventory_sources, credentials, credential_types, execution_environments, organizations
情報: 一緒に移行が必要なリソース: 12 件
[ワークフロー] deploy-wf (id=18)  … ノード 6 個
├─ [組織] Default (id=1)
├─ [インベントリ] local-inv (id=2)  … normal、ホスト 1 台
├─ [プロジェクト] aap-playbooks (id=8)  … git https://gitlab-source.example.com/automation/aap-playbooks.git
│  └─ [認証情報] gitlab-src (id=3)  … Source Control
├─ [インベントリソース] scm-inv-source (id=10)  … scm
│  ├─ [インベントリ] scm-inv (id=3)  … normal、ホスト 1 台
│  └─ [プロジェクト] aap-playbooks (id=8)  … （上に展開済み）
├─ [ジョブテンプレート] hello (id=11)  … Playbook: hello.yml
│  ├─ [プロジェクト] aap-playbooks (id=8)  … （上に展開済み）
│  ├─ [インベントリ] local-inv (id=2)  … normal、ホスト 1 台
│  ├─ [認証情報] linux-ssh (id=4)  … Machine
│  └─ [スケジュール] hello-daily (id=6)
├─ [承認ノード] 本番適用の承認 (id=19)  … 承認ノード（ワークフローと一緒に移行される）
├─ [ジョブテンプレート] site (id=12)  … Playbook: site.yml
│  ├─ [プロジェクト] aap-playbooks (id=8)  … （上に展開済み）
│  ├─ [インベントリ] local-inv (id=2)  … normal、ホスト 1 台
│  ├─ [認証情報] linux-ssh (id=4)  … Machine
│  └─ [実行環境] custom-ee (id=4)  … registry.redhat.io/ansible-automation-platform-25/ee-supported-rhel8:latest
└─ [ジョブテンプレート] fail-job (id=13)  … Playbook: fail.yml
   ├─ [プロジェクト] aap-playbooks (id=8)  … （上に展開済み）
   ├─ [インベントリ] local-inv (id=2)  … normal、ホスト 1 台
   └─ [認証情報] linux-ssh (id=4)  … Machine

■ 一緒に移行が必要なリソース
+--------------------+----+----------------+--------------------------------------------------------------+--------------------------------------------------+
| label              | id | name           | note                                                         | required_by                                      |
+====================+====+================+==============================================================+==================================================+
| ジョブテンプレート | 13 | fail-job       | Playbook: fail.yml                                           | deploy-wf                                        |
| ジョブテンプレート | 11 | hello          | Playbook: hello.yml                                          | deploy-wf                                        |
| ジョブテンプレート | 12 | site           | Playbook: site.yml                                           | deploy-wf                                        |
| 組織               |  1 | Default        |                                                              | aap-playbooks, deploy-wf, fail-job, hello, site  |
| プロジェクト       |  8 | aap-playbooks  | git https://gitlab-source.example.com/automation/aap-p… | deploy-wf, fail-job, hello, scm-inv-source, site |
| インベントリ       |  2 | local-inv      | normal、ホスト 1 台                                          | deploy-wf, fail-job, hello, site                 |
| インベントリ       |  3 | scm-inv        | normal、ホスト 1 台                                          | scm-inv-source                                   |
| インベントリソース | 10 | scm-inv-source | scm                                                          | deploy-wf                                        |
| 認証情報           |  3 | gitlab-src     | Source Control                                               | aap-playbooks                                    |
| 認証情報           |  4 | linux-ssh      | Machine                                                      | fail-job, hello, site                            |
| 実行環境           |  4 | custom-ee      | registry.redhat.io/ansible-automation-platform-25/ee-suppor… | site                                             |
| スケジュール       |  6 | hello-daily    |                                                              | hello                                            |
+--------------------+----+----------------+--------------------------------------------------------------+--------------------------------------------------+
```

</details>

- 表示形式が `table` のときは、ツリーと、種類ごとにまとめた一覧を出します。同じリソースが 2 回目以降に出てきたときは、中身を展開せず「上に展開済み」と表示します。
- カスタムの認証情報タイプには「移行先で作り直しが必要」と注記します。
- `csv` は種類ごとにまとめた一覧だけを、`json` はツリーと一覧の両方を出します。

<details>
<summary>指定できるリソースの書き方</summary>

1 つ目の引数にはリソースの種類を、2 つ目にはテンプレートの名前か ID を指定します。数字だけを指定すると ID として扱います。同じ名前のテンプレートが複数あるときは、候補の ID を示すエラーになるので、ID で指定し直します。

| 種類 | 書き方（どれでも同じ） |
|---|---|
| ジョブテンプレート | `job_template`、`job_templates`、`jt` |
| ワークフロー | `workflow_job_template`、`workflow_job_templates`、`wfjt` |

</details>

### sync

ジョブ履歴を手元の SQLite に保存します。`stats` はこの保存したデータから統計を出します。

```
python3 -m aapstats --profile source sync
python3 -m aapstats --profile source sync --since 2026-08-01 --kinds job,workflow_job,project_update
```

<details>
<summary>結果の例</summary>

```
$ python3 -m aapstats --profile source sync
情報: 保存先: /home/user1/.local/share/aapstats/source.sqlite
情報: job: 新しい履歴 12 件を取得します
情報: workflow_job: 新しい履歴 1 件を取得します
情報: API リクエスト数: 5
■ 取得結果（保存先: /home/user1/.local/share/aapstats/source.sqlite）
+--------------+---------+-----------+-------+---------------------+---------------------+
| kind         | fetched | refreshed | total | oldest              | newest              |
+==============+=========+===========+=======+=====================+=====================+
| job          |      12 |         0 |    12 | 2026-12-07 16:25:59 | 2026-12-07 16:27:16 |
| workflow_job |       1 |         0 |     1 | 2026-12-07 16:26:55 | 2026-12-07 16:26:55 |
+--------------+---------+-----------+-------+---------------------+---------------------+
```

</details>

- 保存先の既定は、実行したユーザーの `~/.local/share/aapstats/<プロファイル名>.sqlite` です。履歴はユーザーごとに別のファイルになります。`--db` で変えられます。接続先ごとにファイルを分け、別の接続先の履歴が混ざりそうなときはエラーにします。
- 初回は残っている履歴をすべて取得します。2 回目以降は、新しいジョブと、前回の時点で終わっていなかったジョブだけを取得します。
- 1 ページ（200 件）ごとに保存するので、途中で止まっても、次回は続きから取得します。進捗は 10 秒ごとに、残り件数と完了までの目安とともに表示します。
- AAP 側で古い履歴が削除されても、保存済みの履歴は消しません。定期的に `sync` すれば、AAP の保持期間より長い期間の統計を取れます。
- 保存したファイルにはお客様環境のデータが含まれるため、権限を 600 にします。

<details>
<summary>オプションの説明</summary>

**`--kinds KINDS`**

取得する履歴の種類を、カンマ区切りで指定します。既定は `job,workflow_job` です。プロジェクトやインベントリの同期の統計も見たいときに、`project_update` や `inventory_update` を加えます。

| 値 | 取得する履歴 |
|---|---|
| `job` | ジョブテンプレートの実行 |
| `workflow_job` | ワークフローの実行 |
| `project_update` | プロジェクトの同期 |
| `inventory_update` | インベントリの同期 |

**`--since DATE`**

初回の取得で、この日以降の履歴だけを取得します。履歴が多く、初回の取得に時間がかかるときに使います。2 回目以降の取得では使われません（前回の続きから取得するため）。

**`--db PATH`**

保存先の SQLite ファイルを指定します。省略すると `~/.local/share/aapstats/<プロファイル名>.sqlite` に保存します。`stats` でも同じファイルを指定します。

</details>

### stats

保存したジョブ履歴から統計を出します。AAP には接続しないため、トークンがなくても動きます。

```
python3 -m aapstats --profile source stats
python3 -m aapstats --profile source stats --since 2026-08-01 --until 2026-11-01
python3 -m aapstats --profile source stats --group-by month
python3 -m aapstats --profile source stats --top 10
python3 -m aapstats --profile source stats --format csv -o stats.csv --wide
```

<details>
<summary>結果の例</summary>

```
$ python3 -m aapstats --profile source stats
■ 集計の条件
+---------------+--------------------------------------------------------------+
| item          | value                                                        |
+===============+==============================================================+
| host          | https://aap-source.example.com                          |
| db            | /home/user1/.local/share/aapstats/so… |
| last_sync     | 2026-12-08 03:41:33                                          |
| kinds         | job, workflow_job                                            |
| period_since  | 指定なし                                                     |
| period_until  | 指定なし                                                     |
| stored_oldest | 2026-12-07 16:25:59                                          |
| stored_newest | 2026-12-07 16:27:16                                          |
| first_job     | 2026-12-07 16:25:59                                          |
| last_job      | 2026-12-07 16:27:16                                          |
| job_count     | 13                                                           |
+---------------+--------------------------------------------------------------+

■ テンプレートごとの統計
+---------------+-------------+--------------+------+------------+--------+--------------+-------------+---------------+------------------+-----------------+--------------+---------------------+------------------+
| template_type | template    | organization | runs | successful | failed | success_rate | avg_elapsed | launch_manual | launch_scheduled | launch_workflow | manual_users | last_run            | template_deleted |
+===============+=============+==============+======+============+========+==============+=============+===============+==================+=================+==============+=====================+==================+
| job_template  | hello       | Default      |    4 |          4 |      0 |       100.00 |        2.20 |             3 |                0 |               1 |            1 | 2026-12-07 16:27:08 | false            |
| job_template  | site        | Default      |    3 |          3 |      0 |       100.00 |        2.50 |             2 |                0 |               1 |            1 | 2026-12-07 16:27:16 | false            |
| job_template  | fail-job    | Default      |    2 |          0 |      2 |         0.00 |        2.20 |             2 |                0 |               0 |            1 | 2026-12-07 16:26:32 | false            |
| job_template  | api-job     | Default      |    1 |          1 |      0 |       100.00 |        2.60 |             1 |                0 |               0 |            1 | 2026-12-07 16:26:43 | false            |
| workflow      | deploy-wf   | Default      |    1 |          1 |      0 |       100.00 |       24.10 |             1 |                0 |               0 |            1 | 2026-12-07 16:26:55 | false            |
| job_template  | scm-inv-job | Default      |    1 |          1 |      0 |       100.00 |        2.50 |             1 |                0 |               0 |            1 | 2026-12-07 16:26:49 | false            |
| job_template  | survey-job  | Default      |    1 |          1 |      0 |       100.00 |        2.20 |             1 |                0 |               0 |            1 | 2026-12-07 16:26:38 | false            |
+---------------+-------------+--------------+------+------------+--------+--------------+-------------+---------------+------------------+-----------------+--------------+---------------------+------------------+
```

</details>

- 既定はテンプレートごとの統計です。実行回数、結果の内訳と成功率、実行時間（平均・最大・合計）、起動方法の内訳（手動、スケジュール、ワークフロー、再実行、コールバック、Webhook）、手動で実行したユーザー数、期間内の初回・最終の実行日時を出します。
- 削除済みのテンプレートの履歴は、起動した時点のテンプレート名で集計し、`template_deleted` を `true` にします。
- `--group-by` で集計の単位を変えます。`organization`、`project`、`inventory`、`execution_environment`、`credential`、`day`、`week`、`month`、`hour`、`weekday` を指定できます。日時の区切りは `--tz`（既定: Asia/Tokyo）に従います。
- `--top N` で、実行回数、失敗率、平均実行時間の上位 N 件を出します。`--by` で 1 つに絞れます。`--min-runs` で、実行回数の少ないテンプレートを除けます。
- 結果の冒頭に、集計した期間、保存済みの期間、ジョブ数を出します。
- 100 万件の履歴で、テンプレート別の集計は 15 秒前後、メモリは 30MB 程度です（認証情報別は 30 秒前後）。

#### ワークフローを集計する

`stats` は、ジョブテンプレートとワークフローの両方を集計します。結果の `template_type` 列が `workflow` の行がワークフローです。ワークフローの行にも、実行回数、成功率、実行時間、起動方法の内訳などが出ます。

ワークフローだけを集計するときは、`--kinds workflow_job` を付けます。

```
# ワークフローだけのテンプレート別の統計
python3 -m aapstats --profile source stats --kinds workflow_job

# 実行回数が多いワークフローの上位 10 件
python3 -m aapstats --profile source stats --kinds workflow_job --top 10 --by runs

# ワークフローの月別の実行回数
python3 -m aapstats --profile source stats --kinds workflow_job --group-by month
```

- ワークフローの実行時間は、中で動いたジョブを含めた、始まりから終わりまでの時間です。
- ジョブテンプレートの行の `launch_workflow` 列は、そのテンプレートがワークフローから起動された回数です。手動やスケジュールでは使われず、ワークフローの部品としてだけ動いているテンプレートを見分けるときに使います。
- `--kinds job` を付けると、ジョブテンプレートだけを集計します。

<details>
<summary>オプションの説明</summary>

**`--since DATE` / `--until DATE`**

集計する期間です。`--since` は指定した日時**以降**、`--until` は指定した日時**より前**に始まったジョブを集計します。省略すると、保存済みの履歴すべてを集計します。保存済みの履歴より前の日付を指定すると、その旨の警告が出ます。

**`--org NAME`**

組織の名前で絞り込みます。名前は完全に一致するものだけを対象にします。複数の組織は、`--org A --org B` のように繰り返して指定します。

**`--name TEXT`**

テンプレートの名前に `TEXT` を含むジョブだけを集計します。大文字と小文字は区別しません。

**`--group-by KEY`**

集計の単位を変えます。省略すると `template`（テンプレートごと）です。

| 値 | 集計の単位 |
|---|---|
| `template` | テンプレート（既定） |
| `organization` / `project` / `inventory` / `execution_environment` | 組織 / プロジェクト / インベントリ / 実行環境 |
| `credential` | 認証情報。1 つのジョブが複数の認証情報を使ったときは、それぞれに 1 回ずつ数える |
| `day` / `week` / `month` | 日 / 週（月曜始まり） / 月 |
| `hour` / `weekday` | 時間帯（0〜23 時） / 曜日。移行先の処理能力を見積もるときに使う |

**`--top N` / `--by KEY` / `--min-runs N`**

`--top N` で、上位 N 件のランキングを出します。既定では次の 3 つを出し、`--by` で 1 つに絞れます。`--group-by` とは同時に使えません。

| `--by` の値 | ランキング |
|---|---|
| `runs` | 実行回数が多いテンプレート |
| `failure_rate` | 失敗率（失敗とエラーの割合）が高いテンプレート |
| `avg_elapsed` | 平均実行時間が長いテンプレート |

`--min-runs N` で、実行回数が N 回未満のテンプレートをランキングから除きます（既定は 1）。1 回しか動いていないテンプレートが失敗率 100% で上位に並ぶのを避けるときに使います。

**`--wide`**

テンプレートごとの統計で、すべての列（最大実行時間、合計実行時間、再実行・コールバック・Webhook での起動回数など）を出します。`--format json` のときは、もともとすべての列を出します。

**`--kinds KINDS`**

集計する履歴の種類です。既定は `job,workflow_job` です。値は `sync` の `--kinds` と同じです。`sync` で取得していない種類は集計できません。

**`--db PATH`**

集計する SQLite ファイルを指定します。省略すると、`sync` と同じ既定の場所（`~/.local/share/aapstats/<プロファイル名>.sqlite`）を読みます。`--db` を指定すれば、プロファイルを指定しなくても動きます。

</details>

### report

移行するかどうかを人が判断するための**判断シート**を出します。ツールは判断の材料と「ツールの提案」を出すだけで、判断は人が書き込みます。

```
# 判断シートを CSV で出す（Excel で開いて書き込む）
python3 -m aapstats --profile source report --format csv --lang ja -o 判断シート.csv

# 前回の判断シートの判断を引き継いで、新しい判断シートを出す
python3 -m aapstats --profile source report --format csv --lang ja --decisions 判断シート.csv -o 判断シート_2回目.csv

# テンプレート単位で選ぶ判断シートを出す（ワークフローを移行すれば、中で呼ぶジョブテンプレートも一緒に移行する）
python3 -m aapstats --profile source report --format csv --lang ja --select-by template -o 判断シート.csv
```

<details>
<summary>結果の例</summary>

```
$ python3 -m aapstats --profile source report --format csv --lang ja -o 判断シート.csv
情報: 取得しています: job_templates, workflow_job_templates, workflow_job_template_nodes, schedules, projects, inventories, inventory_sources, credentials, credential_types, execution_environments, organizations, teams, role_team_assignments, gateway_teams, authenticator_maps
警告: 残っているジョブ履歴は 0 日分で、判定の 90 日に足りません。実行の有無はテンプレートの最終実行日時（last_job_run）で判定しますが、「すべて失敗」の判定と実行回数は、残っている 0 日分だけで数えます
情報: 直近 90 日に実行されたテンプレート 7 件の成功・失敗を数えています
情報: 取得しています: authenticators
情報: リソース: 28 件（API リクエスト数 48）
情報: 結果を保存しました: /opt/aapstats/判断シート.csv
```

判断シート（全 28 行、30 列）のうち、主な行と列の抜粋です。「判断」「判断の理由」「判断者」は、人が書き込む列です（「自動」の行は書き込み不要）。

| リソースの種類 | 名前 | 判断のしかた | 判断 | 判断の理由 | 判断者 | ツールの提案 | 提案の理由 |
|---|---|---|---|---|---|---|---|
| ジョブテンプレート | hello | 人が判断 |   |   |   | 移行対象 | 直近 90 日以内に実行されている（最終: 2026-12-07） |
| ジョブテンプレート | fail-job | 人が判断 |   |   |   | 要確認 | 直近 90 日の実行がすべて失敗している（2 回） |
| ジョブテンプレート | legacy-job | 人が判断 |   |   |   | 移行不要候補 | 一度も実行されていない。どこからも呼ばれていない |
| ワークフロー | deploy-wf | 人が判断 |   |   |   | 移行対象 | 直近 90 日以内に実行されている（最終: 2026-12-07） |
| プロジェクト | aap-playbooks | 自動 | 自動 |   |   | 移行対象 | 移行対象のインベントリソース・ジョブテンプレート・ワークフロー（api-job、deploy-wf、hello ほか 4 件）から使われている |
| 認証情報 | unused-cred | 人が判断 |   |   |   | 移行不要候補 | どこからも使われていない |
| 認証情報 | linux-ssh | 自動 | 自動 |   |   | 移行対象 | 移行対象のジョブテンプレート（api-job、hello、scm-inv-job ほか 2 件）から使われている |
| チーム | ops | 人が判断 |   |   |   | 移行対象 | 認証のマッピング（LDAP など）で使われている |
| Authentication Method | corp-ldap | 人が判断 |   |   |   | 提案なし | 使われ方を自動では判断できないため、人が判断する |

</details>

**判断シートの書き方**

Excel で開き、「判断のしかた」が「人が判断」の行に、次の 3 つの列を書き込みます。書き終えたら、CSV のまま保存します（「CSV UTF-8」でも「CSV（コンマ区切り）」でも読めます）。

| 列 | 書く内容 |
|---|---|
| 判断 | `移行`、`移行しない`、`保留` のいずれか |
| 判断の理由 | 自由に記入（例：「年 1 回の決算処理で使う」） |
| 判断者 | 判断した人の名前 |

- 「判断のしかた」が「人が判断」になるのは、ジョブテンプレート、ワークフロー、チーム、Authentication Method と、どこからも使われていないリソースです。
- それ以外のリソース（プロジェクト、インベントリ、認証情報、認証情報タイプ、実行環境のうち、何かから使われているもの）は「自動」です。判断の列にも「自動」と出ます。移行するテンプレートが使っていれば、自動で移行に含めます。「使っているもの」の列で、何から使われているかが分かります。
- ワークフローの中で呼ばれるジョブテンプレートも、既定では 1 つずつ判断します。ワークフロー単位で決めたいときは、次の「テンプレート単位で選ぶ」を使います。
- 列の並べ替え、メモ用の列の追加、Excel のフィルターは自由です。「リソースの種類」と「ID」の列は、行を特定するのに使うので、消したり書き換えたりしないでください。
- 「ツールの提案」は、判断の参考です。判断の列に自動で写ることはありません。

そのほかの使い方と、判定の決まりは次のとおりです（開くと表示されます）。

<details>
<summary>テンプレート単位で選ぶ（<code>--select-by template</code>）</summary>

ワークフローやジョブテンプレートを単位にして、「これを移行する（使っているものもすべて移行する）」と決めたいときに使います。`--select-by template` を付けると、ワークフローの中で呼ばれるジョブテンプレート（とワークフロー）は「判断のしかた」が「自動」になります。

| リソース | 1 つずつ選ぶ（既定） | テンプレート単位で選ぶ（`--select-by template`） |
|---|---|---|
| ワークフロー（どのワークフローからも呼ばれないもの） | 人が判断 | 人が判断 |
| ワークフローの中で呼ばれるジョブテンプレートとワークフロー | 人が判断 | 自動（呼び出し元のワークフローを移行すれば、一緒に移行する。「使っているもの」の列に、呼び出し元のワークフローが出る） |
| どのワークフローからも呼ばれないジョブテンプレート | 人が判断 | 人が判断 |
| プロジェクト、インベントリ、認証情報など（何かから使われているもの） | 自動 | 自動 |
| どこからも使われていないリソース、チーム、Authentication Method | 人が判断 | 人が判断 |

- 「自動」になったジョブテンプレートでも、呼び出し元のワークフローとは別に、単独で移行したいときは、判断の列に `移行` と書きます。
- 呼び出し元のワークフローを移行しなければ、「自動」のジョブテンプレートは移行しません（`plan` の「使われないため含めない」に出ます）。
- `plan` と `export` には、オプションを付け直す必要はありません。判断シートの「判断のしかた」の列から、選び方を読み取ります。
- `--decisions` で前回の判断を引き継ぐときに `--select-by` を省くと、前回の判断シートの選び方に合わせます。選び方を変えるときは、`--select-by each` か `--select-by template` を付けます。1 つずつ選ぶ判断シートから切り替えると、ワークフローの中のジョブテンプレートに書いてあった `移行` は残ります（「自動で含める行に、人の判断が書かれている」と印が付きます）。ワークフローに任せるなら、判断を消してください。

</details>

<details>
<summary>前回の判断を引き継ぐ（<code>--decisions</code>）</summary>

判断シートは、1 回で書き終える必要はありません。`--decisions 前回の判断シート` を付けて report を実行すると、前回の判断シートに書いた判断・判断の理由・判断者を引き継いだ、新しい判断シートを出します。行は「リソースの種類」と「ID」で突き合わせるので、名前が変わったリソースや、並べ替えた行の判断も引き継げます。

次のような場面で使います。

- レビューを何回かに分ける（1 回目はジョブテンプレートだけ判断し、2 回目に残りを判断する）
- 判断を書いたあとに、AAP のリソースが増えたり減ったりした
- 移行の直前に、最新の状態で判断シートを出し直す（最終実行日時や提案を新しくする）

**例**: 1 回目の判断シートを書いたあとに、AAP で次の変化があった場合

- ジョブテンプレート `patch-db` を新しく作った
- `hello` の名前を `hello-check` に変えた
- `legacy-job` を削除した
- `fail-job` が成功するようになり、提案が「要確認」から「移行対象」に変わった

```
python3 -m aapstats --profile source report --format csv --lang ja --decisions 判断シート_1回目.csv -o 判断シート_2回目.csv
```

1 回目の判断シート（書き込んだもの）:

| 名前 | 判断 | 判断の理由 | 判断者 | ツールの提案 |
|---|---|---|---|---|
| hello | 移行 | 毎日の動作確認で使う | 山田 | 移行対象 |
| fail-job | 保留 | 失敗の原因を確認中 | 山田 | 要確認 |
| legacy-job | 移行しない | 旧システム用 | 佐藤 | 移行不要候補 |

2 回目の判断シート（report が出したもの）:

| 名前 | 判断 | 判断の理由 | 判断者 | ツールの提案 | 前回からの変化 |
|---|---|---|---|---|---|
| hello-check | 移行 | 毎日の動作確認で使う | 山田 | 移行対象 | 名前が変わった（前回: hello） |
| fail-job | 保留 | 失敗の原因を確認中 | 山田 | 移行対象 | 提案が変わった（前回: 要確認） |
| patch-db | | | | 移行対象 | 新規 |

画面には、次の警告が出ます。

```
警告: 前回の判断シートにあった 1 件が、AAP に見つかりません（削除された可能性があります）: ジョブテンプレート legacy-job（ID 14）
```

2 回目の判断シートでは、「前回からの変化」の列で絞り込めば、新しく判断が必要な行（`新規`）や、判断を見直したほうがよい行（`提案が変わった`）だけを確かめられます。

- 末尾の「ツールの提案（コード）」など、コードの列は消さないでください。「提案が変わった」の印は、この列と比べて付けます。
- 引き継ぐのは、判断・判断の理由・判断者の 3 つの列だけです。自分で足したメモの列、列の並べ替え、Excel のフィルターや色は引き継ぎません。メモを残したいときは「判断の理由」に書いてください。
- 「自動」の行に人が判断を書いていた場合も、その判断を引き継ぎ、「自動で含める行に、人の判断が書かれている」と印を付けます。
- 前回は「自動」だった行が、どこからも使われなくなって「人が判断」の行になった場合は、「人が判断する行になった」と印を付けます。判断の列は空欄になるので、判断を書き込んでください。
- 前回の判断シートに書き方の誤りがあると、行番号を示して止まります。
- 複数のファイルに分けて判断した場合は、`--decisions A.csv --decisions B.csv` のように並べて指定します。同じリソースに違う判断が書かれていれば、その行を示して止まります。
- `plan --annotate` で出した CSV も、前回の判断シートとして指定できます。

</details>

<details>
<summary>インベントリソースの扱い</summary>

インベントリソースは、判断シートの行になりません。インベントリと一緒に移行されるためです。インベントリの YAML を GitLab のプロジェクトで管理し、インベントリソースで取り込んでいる場合は、次のように扱います。

| リソース | 判断シートでの扱い | 移行に含まれる条件 |
|---|---|---|
| インベントリ | 移行するテンプレートが使っていれば「自動」。どこからも使われていなければ「人が判断」 | 移行するテンプレートやワークフローが使う |
| インベントリソース | 行にならない | そのインベントリを移行する（`plan` の「依存で含める」に出る） |
| インベントリの YAML を置いたプロジェクト | 「自動」。「使っているもの」の列に「インベントリソース: 名前」と出る | そのインベントリソースを移行する |
| インベントリソースの認証情報と実行環境 | 「自動」 | そのインベントリソースを移行する |

- Playbook とインベントリの YAML が同じプロジェクトにある場合は、テンプレートとインベントリソースの両方から使われていると表示されます。
- ワークフローの中でインベントリを同期するノードも、インベントリを使っているものとして数えます。
- インベントリソースは、同期するまでホストを取り込みません。移行先で作ったあとに、一度同期してください。

</details>

<details>
<summary>判断シートに出さないもの（移行先にも最初からあるもの）</summary>

次のものは、移行先の AAP にも最初からあるため、判断シートに出さず、書き出しもしません。移行すると、移行先の同じ名前のものを移行元の値で上書きしてしまうためです。これらを使うテンプレートなどは、名前のまま書き出し、移行先では移行先の同じ名前のものを使います。

| もの | 見分け方 | 補足 |
|---|---|---|
| AAP の組み込みのリソース | API で `managed` の印が付いているもの | |
| AAP がインストール時に作る実行環境（「Default execution environment」「Minimal execution environment」） | 組織に属さず、上の名前のもの。または、組み込みの実行環境（Control Plane Execution Environment）と前後 10 分以内に作られたもの | 移行先では、移行先の AAP のイメージを使う |
| AAP がインストール時に Default 組織に作るサンプル（「Demo Job Template」「Demo Project」「Demo Inventory」「Demo Credential」） | Default 組織にある（組織に属さないものを含む）、上の名前のもの。ほかの組織にある同じ名前のものは、利用者が作ったものとして扱う | 移行元で中身を変えて使っていたときは、移行先の同じ名前のものも同じように直すか、別の名前のリソースを作り、テンプレートをそちらに付け替えてから移行する |
| ローカル認証（Authentication Method の「Local Database Authenticator」） | 種類がローカル認証のもの | 移行元で無効にしていれば、移行先でもローカルのユーザーでログインできなくなるため。ローカル認証に付いた認証のマッピングは、移行先のローカル認証に付けて書き出す |

- これらを使うテンプレートなどがあれば、`plan` と `export` が警告で知らせます。
- 前のバージョンで作った判断シートに、これらの行が「移行」で残っているときも、エラーにせず警告にし、書き出しません。
- このほかにも、インストールのしかたによって作られるものがあります。`plan` は、組み込みのリソースと同じときに作られたものを見つけてエラーにします（[plan](#plan) の「エラーと警告の一覧」）。

</details>

<details>
<summary>ツールの提案の決め方</summary>

**テンプレートの提案**（既定は 90 日。`--unused-days` か、設定ファイルのプロファイルの `unused_days` で変えられます）

| 提案 | 条件 |
|---|---|
| 移行対象 | 直近 90 日以内に実行されている |
| 要確認 | 直近 90 日の実行がすべて失敗している。または、90 日以上実行されていないが、有効なスケジュールか、移行不要候補でないワークフローから呼ばれている |
| 移行不要候補 | 90 日以上実行されておらず、どこからも呼ばれていない |

- 呼び出し元のワークフローが移行不要候補なら、呼ばれていないものとして扱います。使われていないワークフローの部品が、要確認に残り続けないようにするためです。
- 「すべて失敗」の判定では、直近に実行したテンプレートごとに API で件数を数えます。省くときは `--no-failure-check` を付けます。その場合、判断シートの「期間内の実行回数」と「成功率」は空欄になります。

**関連リソースの提案**

プロジェクト、インベントリ、認証情報、認証情報タイプ（カスタムのもの）、実行環境、チームは、使っているもののうち、いちばん強い提案（移行対象 > 要確認 > 移行不要候補）を引き継ぎます。どこからも使われていなければ移行不要候補です。

- テンプレート以外からの参照も数えます。プロジェクトの SCM 認証情報、インベントリソース、ワークフローの同期ノード、実行環境のレジストリ認証情報などです。
- 組織の Galaxy 認証情報と、組織の既定の実行環境は、移行対象にします。組織は移行する前提のためです。
- ジョブテンプレートに実行環境を指定していないときは、AAP と同じ順（プロジェクトの既定 → 組織の既定 → 全体の既定）で実行環境を決めます。全体の既定も設定されていないときは、最後のジョブが実際に使った実行環境を「使っているもの」の列に出します。ただし、この参照だけでは移行の対象にしません。提案は「移行不要候補」（判断のしかたは「自動」）で、移行先では移行先の既定の実行環境を使います。`plan` も、この実行環境を「使われないため含めない」として扱います。
- 認証のマッピング（LDAP など）で使われているチームは、移行対象にします。
- Authentication Method は、使われ方を自動では判断できないため、提案を出しません（「提案なし」）。
- AAP の組み込みのリソースと、移行先にも最初からあるものは、判断シートに含めません（上の「判断シートに出さないもの」）。

</details>

<details>
<summary>判断シートの列</summary>

| 列 | 内容 |
|---|---|
| リソースの種類（コード） / リソースの種類 / ID / 名前 / 組織 | どのリソースの行か |
| 判断のしかた | `人が判断` か `自動` |
| 判断 / 判断の理由 / 判断者 | 人が書き込む列 |
| ツールの提案 / 提案の理由 | ツールの見立てと、その理由 |
| 使っているもの | このリソースを使っているテンプレートなど |
| 前回からの変化 | `--decisions` を付けたときの、前回の判断シートからの変化 |
| 最終実行日時 / 期間内の実行回数 / 成功率(%) | テンプレートの実行の状況（期間は `--unused-days` の日数） |
| 有効なスケジュール / 呼び出し元ワークフロー | テンプレートを起動する経路 |
| プロジェクト / Playbook / インベントリ | ジョブテンプレートの中身 |
| ロール | チームが持つロール |
| 認証の種類 / 有効 / サーバーURI / マッピング数 | Authentication Method の中身 |
| 説明 / 作成者 / 更新者 | 誰に確認すればよいかの手がかり |
| ツールの提案（コード） | 前回からの変化を調べるために使う列 |

</details>

<details>
<summary>出力の形式と絞り込み</summary>

- `table`: 判断の条件、サマリー（種類ごとの件数、判断のしかた、ツールの提案、判断の状況の内訳）、種類ごとの一覧。画面で全体をつかむ用で、判断は書き込めません。
- `csv`: 判断シート。
- `json`: `conditions`、`summary`、`items`
- `--resource` でリソースの種類を、`--only` でツールの提案（`migrate`、`review`、`unneeded`、`none`）を絞れます。サマリーは、絞り込む前の全体で出します。

</details>

### plan

判断を書き込んだ判断シートを読み、判断の漏れや矛盾がないかを確かめます。移行するリソースの一覧と、それぞれを移行する理由も出します。問題がなくなるまで判断シートを直して plan をくり返し、問題がなくなったら [export](#export) で書き出します。

```
# 結果を判断シートに書き込んだ CSV を出す（直すときはこちらを使う）
python3 -m aapstats --profile source plan --decisions 判断シート.csv --annotate 判断シート_確認1回目.csv

# 結果を画面に表で出す（全体の件数を見るとき）
python3 -m aapstats --profile source plan --decisions 判断シート.csv --lang ja

# 画面に出す結果を、ファイルにも残す
python3 -m aapstats --profile source plan --decisions 判断シート.csv --lang ja -o plan_結果.txt
```

- 画面の表では、長いエラーの理由も途中で切らず、折り返して全文を出します。
- `-o` を付けると、画面に出す結果をファイルに保存します。Excel で絞り込みたいときは、`--format csv --lang ja -o plan_結果.csv` で CSV にします（どの表の行かを示す「section」の列が付きます）。
- 修正シートを使うときは `--modifications` を付けます（[修正シート](#移行するときに名前や組織を直す修正シート)）。

**判断シートの直し方（`--annotate`）**

画面の表と判断シートを見比べる必要はありません。`--annotate` を付けると、判断シートの各行の先頭に plan の結果の 4 列を足した CSV を出します。この CSV を Excel で開き、「確認の結果」の列で絞り込めば、直す行だけが表示されます。

| 足す列 | 内容 |
|---|---|
| 確認の結果 | `エラー`（直すまで export できない）、`警告`（確かめてほしい）、`OK` |
| 問題の内容 | エラーと警告の内容。1 つの行に複数あれば ` / ` でつなぐ |
| plan での扱い | `移行する（人が判断）`、`移行する（依存で含める）`、`移行しない（人が判断）`、`含めない（移行するものが使わない）`、`未判断`、`保留` |
| 移行する理由 | 移行する場合の理由（例: 「移行する hello、site が使う」） |

直すときの流れは次のとおりです。

1. `--annotate` を付けて plan を実行する（例: `判断シート_確認1回目.csv` ができる）
2. `判断シート_確認1回目.csv` を Excel で開き、「確認の結果」が `エラー` の行を絞り込む
3. 同じファイルの「判断」の列を直し、CSV のまま保存する
4. 直したファイルを `--decisions` に指定し、`--annotate` の出力先を変えて、もう一度 plan を実行する

```
python3 -m aapstats --profile source plan --decisions 判断シート_確認1回目.csv --annotate 判断シート_確認2回目.csv
```

5. 「確認の結果」がすべて `OK` か `警告` になるまで、2〜4 をくり返す。最後にできたファイルを export の `--decisions` に指定する

- 前回足した 4 列は、plan を実行するたびに新しい結果で入れ替わります。列が増えていくことはありません。
- 判断シートにはないが、移行に含めるリソース（インベントリソース、スケジュール、組織）は、末尾に行を足します。「plan での扱い」で、何が一緒に移行されるかを確かめられます。この行は判断の対象ではないので、次の plan では読み飛ばします。
- 出力する CSV の文字コードは、元の判断シートに合わせます（Excel の「CSV（コンマ区切り）」で保存した Shift_JIS なら、Shift_JIS で出します）。

<details>
<summary>--annotate の出力の例</summary>

ジョブテンプレート active の判断が空欄で、in-live-wf を「移行しない」にした判断シートの場合です（主な列だけを抜粋）。

| 確認の結果 | 問題の内容 | plan での扱い | 移行する理由 | リソースの種類 | 名前 | 判断 |
|---|---|---|---|---|---|---|
| エラー | [エラー] まだ判断していない | 未判断 | | ジョブテンプレート | active | |
| エラー | [エラー] 「移行しない」と判断したが、移行する live-wf が使っている。このリソースを移行するか、使っている側を移行しないかを決めてください | 移行しない（人が判断） | | ジョブテンプレート | in-live-wf | 移行しない |
| OK | | 移行する（人が判断） | 人が移行と判断（判断者: 山田） | ジョブテンプレート | sched-only | 移行 |
| OK | | 移行しない（人が判断） | | ジョブテンプレート | never | 移行しない |
| OK | | 移行する（依存で含める） | 移行する in-live-wf、sched-only が使う | プロジェクト | main-proj | 自動 |
| OK | | 移行する（依存で含める） | 移行する sched-only が使う | スケジュール | nightly | |

</details>

**結果の見方**

結果は次の 3 つの表で出ます。

| 表 | 内容 |
|---|---|
| サマリー | 種類ごとの、移行する数（人が移行と判断した数、依存で含める数）、移行しない数、使われないため含めない数 |
| 問題 | エラーと警告の一覧。判断シートのどの行かも示す。エラーが先に、判断シートの行の順に並ぶ |
| 移行するリソース | 移行するリソースと、その理由（「人が移行と判断」「移行する X が使う」） |
| 修正 | `--modifications` を付けたときだけ。当てた修正（直す前の値、直したあとの値、修正の理由、修正者） |

<details>
<summary>結果の例</summary>

```
$ python3 -m aapstats --profile source plan --decisions 判断シート.csv --lang ja
情報: 取得しています: job_templates, workflow_job_templates, workflow_job_template_nodes, schedules, projects, inventories, inventory_sources, credentials, credential_types, execution_environments, organizations, teams, role_team_assignments, gateway_teams, authenticator_maps
情報: 取得しています: authenticators
情報: 問題はありません。移行するリソースは 21 件です。この内容で export できます
■ サマリー
+-----------------------+------------+----------------+--------------+------------+------------------------+
| 種類                  | 移行する数 | 人が移行と判断 | 依存で含める | 移行しない | 使われないため含めない |
+=======================+============+================+==============+============+========================+
| 組織                  |          1 |              0 |            1 |          0 |                      0 |
| 認証情報タイプ        |          1 |              0 |            1 |          0 |                      0 |
| 認証情報              |          3 |              0 |            3 |          1 |                      1 |
| 実行環境              |          2 |              1 |            1 |          0 |                      1 |
| プロジェクト          |          1 |              0 |            1 |          0 |                      2 |
| インベントリ          |          2 |              0 |            2 |          1 |                      1 |
| インベントリソース    |          1 |              0 |            1 |          0 |                      0 |
| ジョブテンプレート    |          6 |              6 |            0 |          2 |                      0 |
| ワークフロー          |          1 |              1 |            0 |          0 |                      0 |
| スケジュール          |          1 |              0 |            1 |          0 |                      0 |
| チーム                |          1 |              1 |            0 |          0 |                      0 |
| Authentication Method |          1 |              1 |            0 |          1 |                      0 |
+-----------------------+------------+----------------+--------------+------------+------------------------+

■ 移行するリソース（21 件）
+-----------------------+----+-------------------------------+-------------------------------------------------------------+
| 種類                  | ID | 名前                          | 理由                                                        |
+=======================+====+===============================+=============================================================+
| 組織                  |  1 | Default                       | 移行する aap-playbooks、api-job、deploy-wf ほか 6 件 が使う |
| 認証情報タイプ        | 32 | api-token-type                | 移行する api-cred が使う                                    |
| 認証情報              |  5 | api-cred                      | 移行する api-job が使う                                     |
| 認証情報              |  3 | gitlab-src                    | 移行する aap-playbooks が使う                               |
| 認証情報              |  4 | linux-ssh                     | 移行する api-job、fail-job、hello ほか 3 件 が使う          |
| 実行環境              |  1 | Minimal execution environment | 人が移行と判断（判断者: 検証）                              |
| 実行環境              |  4 | custom-ee                     | 移行する site が使う                                        |
| プロジェクト          |  8 | aap-playbooks                 | 移行する api-job、deploy-wf、fail-job ほか 5 件 が使う      |
| インベントリ          |  2 | local-inv                     | 移行する api-job、deploy-wf、fail-job ほか 3 件 が使う      |
| インベントリ          |  3 | scm-inv                       | 移行する scm-inv-job、scm-inv-source が使う                 |
| インベントリソース    | 10 | scm-inv-source                | 移行する deploy-wf、scm-inv が使う                          |
| ジョブテンプレート    | 16 | api-job                       | 人が移行と判断（判断者: 検証）                              |
| ジョブテンプレート    | 13 | fail-job                      | 人が移行と判断（判断者: 検証）。移行する deploy-wf が使う   |
| ジョブテンプレート    | 11 | hello                         | 人が移行と判断（判断者: 検証）。移行する deploy-wf が使う   |
| ジョブテンプレート    | 17 | scm-inv-job                   | 人が移行と判断（判断者: 検証）                              |
| ジョブテンプレート    | 12 | site                          | 人が移行と判断（判断者: 検証）。移行する deploy-wf が使う   |
| ジョブテンプレート    | 15 | survey-job                    | 人が移行と判断（判断者: 検証）                              |
| ワークフロー          | 18 | deploy-wf                     | 人が移行と判断（判断者: 検証）                              |
| スケジュール          |  6 | hello-daily                   | 移行する hello が使う                                       |
| チーム                |  1 | ops                           | 人が移行と判断（判断者: 検証）                              |
| Authentication Method |  2 | corp-ldap                     | 人が移行と判断（判断者: 検証）                              |
+-----------------------+----+-------------------------------+-------------------------------------------------------------+
```

</details>

**エラーと警告の一覧**

エラーがあると、直すまで export できません（終了コードは 3）。

| エラー | 直し方 |
|---|---|
| 人が判断する行で、判断が空欄のもの、「保留」のもの、行が消されているもの | 判断を書く |
| 判断の書き方の誤り、リソースの種類や ID の誤り | 判断シートの行を直す |
| 判断シートにあるが、AAP に見つからない（削除された可能性がある） | report に `--decisions` を付けて判断シートを出し直す（判断は引き継がれる） |
| 「移行しない」と判断したのに、移行するものが使っている（例: 移行するワークフローの中で呼ばれるジョブテンプレート） | どちらかの判断を変える。または[移行しないで、移行先で手で作る](#移行しないで移行先で手で作る) |
| 移行するものが使っているのに、AAP に見つからない | 削除されていないか、トークンのユーザーに読む権限があるかを確かめる |
| 使うインベントリ、認証情報、実行環境と同じ名前のものが、移行先に 2 つ以上できる | [修正シート](#移行するときに名前や組織を直す修正シート)で、どちらかの名前を変える |
| AAP のインストール時に作られたと思われる | aapstats の開発者に、エラーの種類と名前を知らせる。扱いを決めて aapstats を直してから続ける |
| チームのロールに、カスタムロール（お客様が作ったロールの定義）を使っている | 移行先の AAP で同じ名前と権限のロールを先に作り、plan と export に `--allow-custom-roles` を付ける（エラーが警告になる） |
| 修正シートの問題（「修正シート:」で始まるもの） | [修正シート](#移行するときに名前や組織を直す修正シート)の「修正シートを使うときのエラーと警告」を見る |

| 警告（export は止めないが、確かめてほしいこと） | 確かめること |
|---|---|
| 判断シートの名前と AAP の名前が違う | ID で対応づけたので、行の取り違えがないか |
| 移行するチームのロールの対象を移行しない | 移行先ではそのロールが付かない。必要なら移行先で付ける |
| 移行する Authentication Method のマッピングが、移行しないチームや組織を指している | マッピングの指す先も移行するか |
| 移行するリソースに、ユーザーに直接付けたロールがある | ユーザーとユーザーへのロールは移行しない。必要なら移行先で付け直すか、チームのロールに置き換える（システム管理者へのロールは知らせない） |
| 移行するものが、移行先にも最初からあるもの（インストール時の実行環境、Demo のリソース、ローカル認証のマッピング）を使う | 移行先の同じ名前のものを使ってよいか（[report](#report) の「判断シートに出さないもの」） |

<details>
<summary>エラーの詳しい理由</summary>

- **同じ名前のものが移行先に 2 つ以上できる**: 移行先の AAP（`ansible.controller` のモジュール）は、テンプレートなどが使うインベントリ、認証情報、実行環境を、組織で絞らずに名前だけで探します。別の組織に同じ名前のものがあると、どれを使うかが決まらず、テンプレートを作れません。移行先にも最初からあるもの（組み込みのものなど）も数えます。
- **インストール時に作られたと思われる**: 移行するものの中に、組み込みのリソース（組み込みの実行環境と認証情報）と前後 10 分以内に作られたものがあれば、エラーにします。インストールのしかた（Automation Hub を一緒に入れたかなど）や AAP のバージョンによっては、「判断シートに出さないもの」のほかにも作られるものがあり、移行すると移行先の同じ名前のものを上書きします。名前の一覧では知らないものを外せないため、作られた時刻で見つけます。組織は対象にしません（Default 組織の設定は、お客様の設定として移します）。
- **カスタムロール**: aapstats はカスタムロールの定義を移行しません。移行先に同じ名前のロールがないと、aap-config の 15 番（チームのロール）が失敗します。`--allow-custom-roles` は、移行先でロールを作ったことを知らせるためのもので、plan からは移行先のロールを確かめられません。

</details>

<details>
<summary>依存で含めるもの</summary>

人が「移行」と判断したものが使うリソースを、自動で含めます。ワークフローの中で呼ばれるテンプレート、プロジェクト、インベントリとインベントリソース、認証情報とカスタムの認証情報タイプ、実行環境、スケジュール、組織です。AAP の組み込みのリソースと、AAP がインストール時に作る実行環境、Demo のリソース、ローカル認証は、移行先にも最初からあるので含めません。

</details>

<details>
<summary>複数の判断シートを使うとき</summary>

組織ごとや担当者ごとに判断シートを分けて判断した場合は、`--decisions` を並べて指定します。plan は、すべての判断シートをまとめて確かめます。

```
python3 -m aapstats --profile source plan --decisions 組織A.csv --decisions 組織B.csv --annotate 確認1回目.csv
```

- 判断シートの分け方は自由です。report で出した判断シートを複製し、担当の行だけを残す、または担当外の行を空欄のまま残す、のどちらでもかまいません。
- 同じリソースが複数の判断シートにあるときは、判断が書かれているほうを使います。両方に違う判断（「移行」と「移行しない」など）が書かれていれば、エラーになります。
- どの判断シートにも判断がない「人が判断」の行は、「まだ判断していない」エラーになります。分担の漏れも、ここで分かります。
- `--annotate` は、すべての判断シートを 1 つの CSV にまとめます。どのファイルの何行目かが分かるよう、「判断シートのファイル」と「行」の列を足します。2 回目以降は、まとめた CSV を 1 つだけ `--decisions` に指定して直していけます。元の担当ごとのファイルを直して、もう一度並べて指定してもかまいません。

</details>

#### 移行するときに名前や組織を直す（修正シート）

移行元の設定に誤りがあるリソースは、そのまま移行するのが正しいとは限りません。たとえば、本来は組織 A で作るべきプロジェクトを、移行元では Default 組織に作っていた場合です。移行元の AAP を直さずに、移行先では正しい設定で作りたいときは、修正シートを使います。

修正シートは、直す内容を 1 行に 1 項目ずつ書いた CSV です。移行元の AAP には何も書き込みません。plan と export は、AAP から読んだ内容に修正を当ててから、確認と書き出しをします。

**手順**

1. 判断シートの問題がなくなったら、移行するリソースの修正シートのひな形を出す

   ```
   python3 -m aapstats --profile source plan --decisions 判断シート_確認3回目.csv --modification-template 修正シート.csv
   ```

2. ひな形を Excel で開き、直したい行の「直したあとの値」を書き換え、「修正の理由」と「修正者」を書く。ほかの行は、そのままでかまわない
3. 修正したあとの状態で plan を実行し、問題がなくなるまで直す（結果の CSV に「修正の内容」の列が足される）

   ```
   python3 -m aapstats --profile source plan --decisions 判断シート_確認3回目.csv --modifications 修正シート.csv --annotate 判断シート_確認4回目.csv
   ```

4. 書き出すときは、export にも同じ修正シートを `--modifications` で指定する（[export](#export)）

修正シートの例です（ひな形から、書き換えた行だけを抜き出したもの）。

```
リソースの種類,ID,名前（確認用）,直す項目,直したあとの値,修正の理由,修正者
プロジェクト,8,aap-playbooks,組織,OrgA,作成時に組織を誤った,山田
ジョブテンプレート,12,site,名前,site-deploy,命名規則に合わせる,山田
```

**ひな形の見方**

- ひな形には、移行するリソース（依存で含めるものも含む）ごとに、名前、組織、説明と、種類ごとの主な設定（プロジェクトのブランチ、テンプレートのプロジェクト、インベントリ、Playbook、認証情報、実行環境など）が、1 行に 1 項目で出ます。
- 「今の値」と「直したあとの値」の両方に、今の値が入っています。直したい行の「直したあとの値」だけを書き換え、「修正の理由」と「修正者」を書きます。
- 「直したあとの値」が「今の値」と同じ行は、修正として扱いません。行を消さなくてもかまいません（消してもかまいません）。
- ひな形にない項目を直すときは、行を書き足します（「今の値」は空でかまいません）。
- ひな形を作ったあとに AAP の設定が変わると、「今の値」と AAP の値が違うという警告が出ます。その行の値を確かめてください。
- 判断シートを直して移行するリソースが変わったら、ひな形を出し直し、書き換えた行を写します。

**列の書き方**

| 列 | 書くこと |
|---|---|
| リソースの種類 | 判断シートと同じ書き方（`プロジェクト`、`ジョブテンプレート` など）。英語のコード（`project` など）でもよい |
| ID | 移行元の AAP の ID。判断シートの ID の列にある。インベントリソース、スケジュール、組織など、判断シートにないリソースの ID は、先に修正シートなしで `plan --annotate` を実行し、出た CSV の末尾の行で確かめる（移行するリソースだけが載る） |
| 名前（確認用） | 移行元の名前。ID の書き間違いに気づくために使う。AAP の名前と違うと警告になる（ID で対応づける） |
| 直す項目 | 下の「直せる項目」の表の名前。API の項目名（`scm_branch` など）でもよい |
| 直したあとの値 | 移行先で使う値。プロジェクトやインベントリなど、ほかのリソースを指す項目には、そのリソースの名前を書く（名前も直したときは、直したあとの名前）。ジョブテンプレートの認証情報は、複数をコンマで区切って書く |
| 修正の理由、修正者 | 記録に残す。export の `manifest.yml` に入る |

直せる項目は次のとおりです。

| 直す項目 | 使える種類 | 空にできるか |
|---|---|---|
| `名前` | すべて | できない |
| `組織` | 組織のある種類（組織そのものと、ジョブテンプレートを除く） | できない |
| `説明` | すべて | できる |
| `プロジェクト`、`インベントリ`、`認証情報`、`実行環境`、`既定の実行環境` | その項目を持つ種類（インベントリソースの `プロジェクト` は、ソースのプロジェクト） | できる（その項目を外す）。ジョブテンプレートの `認証情報` は複数を書ける |
| `ブランチ`、`Playbook`、`制限`、`ソースのパス`、`スケジュール`（rrule） | その項目を持つ種類 | できる |
| `変数`（インベントリ）、`追加の変数`（テンプレート） | その項目を持つ種類 | できる |
| `フォーク数`、`タイムアウト`、`有効` などの数値と真偽値 | その項目を持つ種類 | できない |

次の項目は、修正シートでは直せません。入力しても使い道がなく、誤りの元になるためです。

| 項目 | 直せない理由と、代わりの方法 |
|---|---|
| ジョブテンプレートの `組織` | AAP では、テンプレートの組織は常にプロジェクトの組織になる（テンプレートに別の組織を指定して保存しても、プロジェクトの組織に戻る）。組織を変えたいときは、プロジェクトの組織を直すか、テンプレートのプロジェクトを別の組織のプロジェクトに付け替える。テンプレートの組織は自動でそろう。プロジェクトと同じ組織を書いた行は、何もせずに受け付ける |
| プロジェクトの `URL` | 移行先の GitLab の URL への置き換えは、bundle が作る `mapping.yml` の `scm_urls` で行う。修正シートで移行先の URL を書くと、bundle が置き換えの対象と見なさない |
| 実行環境の `イメージ` | 移行先のイメージへの置き換えは、`mapping.yml` の `execution_environment_images` で行う |

<details>
<summary>直すときの決まり</summary>

- 名前を直したときは、そのリソースを使っている側（テンプレートが使うプロジェクトの名前、ワークフローのノード、チームのロール、認証のマッピングなど）も、直したあとの名前で書き出します。使っている側を修正シートに書く必要はありません。
- 組織を直したときは、使っている側の組織も直す必要があることがあります（下の「エラーになるもの」を見てください）。
- 修正は、シートの行の順ではなく、組織の名前 → ほかのリソースの名前 → 組織 → そのほかの項目の順に当てます。そのため、組織の値には、直したあとの組織の名前を書きます。
- 移行元にない組織の名前を書くと、新しく作る組織として扱います。新しい組織には、組織の設定（既定の実行環境など）やチームのロールを書き出さないので、移行先で設定します。
- 組み込みのリソース、AAP がインストール時に作る実行環境（Default execution environment など）と Demo のリソース、Authentication Method は直せません。Authentication Method は、移行先で直してください。
- 同じリソースの同じ項目に違う値を 2 回書くと、エラーになります。
- プロジェクトの組織を直すと、そのプロジェクトを使う、移行するジョブテンプレートの組織も、プロジェクトの組織に自動でそろえます。テンプレートのプロジェクトを、別の組織のプロジェクトに直したときも同じです。AAP では、テンプレートの組織は、常にプロジェクトの組織になるためです。自動で直したものは、plan と export の「修正」の一覧に、修正者「aapstats（自動）」として出し、`manifest.yml` にも残します。

</details>

<details>
<summary>修正シートを使うときのエラーと警告</summary>

修正シートを指定すると、plan は、修正したリソースにかかわる次のものもエラーにします。移行先で作れない組み合わせだからです。

- ジョブテンプレートの組織を書いた行で、値がプロジェクトの組織と違う（テンプレートの組織は直せません。上の「修正シートでは直せない項目」を見てください）
- プロジェクトの URL、実行環境のイメージを書いた行（`mapping.yml` で置き換えます）
- インベントリソースのインベントリの組織と、ソースのプロジェクトの組織が違う。移行先の AAP は、ソースのプロジェクトを、インベントリの組織の中で探します。インベントリの組織も、修正シートで同じ組織に直します
- 同じ組織に、同じ名前の同じ種類のリソースが 2 つになる。組織の名前が、ほかの組織と同じになる
- 修正シートの書き方の誤り（種類、ID、項目の誤り）、AAP にないリソースや名前を指している

次のものは警告にします。

- ジョブテンプレートの組織と、使うインベントリの組織が違う（移行先でも、組織をまたいで使う権限が要ります）
- 直したリソースを移行しない（修正は書き出しに表れません）
- 認証のマッピングが指すチームの組織を、修正シートで移した（移行先で、マッピングの組織を直します）

`plan --annotate` の CSV では、「修正の内容」の列に、行ごとの修正（例: `組織: Default → OrgA`）が出ます。修正シートの行の問題は、そのリソースの行の「問題の内容」に、修正シートのファイル名と行の番号を付けて出ます。

画面の「修正」の表には、当てた修正だけが出ます。当てられなかった修正は、「問題」の表に「修正シート:」で始まるエラーとして出ます。

</details>

#### 移行しないで、移行先で手で作る

修正シートで直すより、移行先で作り直したほうが早いリソースもあります。その場合は、判断シートで「移行しない」にし、移行したあとに移行先の AAP の画面で作ります。

移行しないリソースを、移行するリソースが使っていると、plan はエラーにします（移行先で、使っている側を作れないため）。この場合は、次のどちらかにします。

- 使っている側も「移行しない」にして、両方を移行先で作る
- 移行しないことをやめて、修正シートで直して移行する

手で作るときは、次の順番にします。

1. plan で、エラーがないことを確かめる（エラーがなければ、移行するリソースの中に、手で作るリソースを使うものはない）
2. export と aap-config で移行する
3. 移行先の AAP の画面で、手で作るリソースを作る。移行したプロジェクトやインベントリ、認証情報を使ってかまわない。使われる側から先に作る（例: プロジェクト → ジョブテンプレート → スケジュール）
4. 手で作ったリソースに、チームのロールを画面で付ける。移行しないリソースへのロールは書き出さないためです。付けるロールは、plan の警告「ロール … の対象は移行しないため、移行先では付与されない」で確かめる
   - 手で作る認証情報のパスワードやトークンは、移行の前に、誰が用意するかを決めておく
5. 手で作ったジョブテンプレートを、ワークフローのノードやスケジュールで使うときは、それらも手で作るか、設定し直す

### export

`plan` と同じ確認を行い、問題がなければ、移行するリソースを YAML のファイルに書き出します。問題があれば、何も書き出さずに終了コード 3 で終わります。書き出したファイルは、移行先でリソースを作る playbook（定義のリポジトリ）が読み込みます。

```
python3 -m aapstats --profile source export --decisions 判断シート.csv --output-dir export/
```

| オプション | 内容 |
|---|---|
| `--decisions CSV` | plan で問題がなくなった判断シート（複数指定可）。`plan --annotate` の最後の CSV をそのまま指定できる |
| `--modifications CSV` | plan で使ったものと同じ修正シート（複数指定可）。当てた修正は、`manifest.yml` の `modifications` に、直す前の値、直したあとの値、修正の理由、修正者とともに記録する（[修正シート](#移行するときに名前や組織を直す修正シート)） |
| `--allow-custom-roles` | plan で付けたときは、export にも付ける（plan の「エラーと警告の一覧」） |
| `--no-inventory-instance-groups` | インベントリのインスタンスグループを書き出さない（下の「インベントリのインスタンスグループを外す」） |
| `--output-dir DIR` | 書き出し先。空のディレクトリか、まだないディレクトリを指定する |
| `--force` | 書き出し先が空でなくても上書きする |

修正シートを使うときの例です。画面に出す結果（書き出したファイルの一覧と、確かめてほしいこと）を、`-o` でファイルにも残せます。

```
python3 -m aapstats --profile source export --decisions 判断シート_確認4回目.csv --modifications 修正シート.csv --output-dir export/ --lang ja -o export_結果.txt
```

<details>
<summary>結果の例</summary>

```
$ python3 -m aapstats --profile source export --decisions 判断シート.csv --output-dir export/
情報: 取得しています: job_templates, workflow_job_templates, workflow_job_template_nodes, schedules, projects, inventories, inventory_sources, credentials, credential_types, execution_environments, organizations, teams, role_team_assignments, gateway_teams, authenticator_maps
情報: 取得しています: authenticators
警告: 認証情報 gitlab-src は組織に属していません（移行元では作成者の個人の持ち物）。移行先で作るには持ち主（ユーザー、チーム、組織）が必要なため、適用するときに持ち主を決めてください
警告: テンプレート survey-job のサーベイの質問「管理パスワード」はパスワードの既定値を持っています。値は書き出さないため、移行先で入れ直してください
情報: 書き出しました: /opt/aapstats/export（ファイルの権限は 600）。秘密の値は vault_template.yml を元に Vault で入れてください
■ 書き出したファイル（/opt/aapstats/export）
+-------------------------------+-----------------------------------------------------------+------------------------------------------+-------+
| file                          | variable                                                  | module                                   | count |
+===============================+===========================================================+==========================================+=======+
| 01_organizations.yml          | aap_organizations                                         | ansible.platform.organization            |     1 |
| 02_teams.yml                  | aap_teams                                                 | ansible.platform.team                    |     1 |
| 03_credential_types.yml       | aap_credential_types                                      | ansible.controller.credential_type       |     1 |
| 04_credentials.yml            | aap_credentials                                           | ansible.controller.credential            |     3 |
| 05_execution_environments.yml | aap_execution_environments                                | ansible.controller.execution_environment |     2 |
| 06_organization_settings.yml  | aap_organization_settings                                 | ansible.controller.organization          |     1 |
| 07_projects.yml               | aap_projects                                              | ansible.controller.project               |     1 |
| 08_inventories.yml            | aap_inventories                                           | ansible.controller.inventory             |     2 |
| 09_inventory_sources.yml      | aap_inventory_sources                                     | ansible.controller.inventory_source      |     1 |
| 10_hosts.yml                  | aap_hosts                                                 | ansible.controller.host                  |     1 |
| 11_groups.yml                 | aap_groups                                                | ansible.controller.group                 |     1 |
| 12_job_templates.yml          | aap_job_templates                                         | ansible.controller.job_template          |     6 |
| 13_workflow_job_templates.yml | aap_workflow_job_templates                                | ansible.controller.workflow_job_template |     1 |
| 14_schedules.yml              | aap_schedules                                             | ansible.controller.schedule              |     1 |
| 15_team_roles.yml             | aap_team_roles                                            | （適用時に ID を引く）                   |     1 |
| 16_authenticators.yml         | aap_authenticators                                        | ansible.platform.authenticator           |     1 |
| 17_authenticator_maps.yml     | aap_authenticator_maps                                    | ansible.platform.authenticator_map       |     1 |
| vault_template.yml            | vault_credentials / vault_authenticators                  | （秘密の値のひな形）                     |     4 |
| mapping_values.yml            | scm_urls / execution_environment_images / instance_groups | （置き換えの対応表の材料）               |     3 |
| manifest.yml                  |                                                           | （判断の記録）                           |    15 |
+-------------------------------+-----------------------------------------------------------+------------------------------------------+-------+

■ 確かめてほしいこと（2 件）
+-------------------------------------------------------------+
| message                                                     |
+=============================================================+
| 認証情報 gitlab-src は組織に属していません（移行元では作成… |
| テンプレート survey-job のサーベイの質問「管理パスワード」… |
+-------------------------------------------------------------+
```

書き出した `12_job_templates.yml` の先頭です。

```yaml
# aapstats 0.1.0 export
# 移行元: https://aap-source.example.com
# 書き出した日時: 2026-12-07T18:42:10Z
# モジュール: ansible.controller.job_template
# 件数: 6
---
aap_job_templates:
  - name: "hello"
    organization: "Default"
    description: "毎日の動作確認"
    project: "aap-playbooks"
    inventory: "local-inv"
    credentials:
      - "linux-ssh"
    job_type: "run"
    playbook: "hello.yml"
    forks: 0
    verbosity: 0
    timeout: 0
    use_fact_cache: false
    become_enabled: false
    diff_mode: false
    allow_simultaneous: false
    job_slice_count: 1
    force_handlers: false
    prevent_instance_group_fallback: false
    survey_enabled: false
  ...
```

</details>

- 書き出し先は、空のディレクトリか、まだないディレクトリを指定します。空でないディレクトリに上書きするときは `--force` を付けます。
- ファイルの権限は 600、ディレクトリの権限は 700 にします。認証情報の秘密でない入力値（ユーザー名や接続先など）を含むためです。
- 項目名は、EE のモジュール（`ansible.controller` / `ansible.platform`）の引数名にそろえています。参照先は、ID ではなく名前で書きます。移行先では ID が変わるためです。

<details>
<summary>インベントリのインスタンスグループを外す（<code>--no-inventory-instance-groups</code>）</summary>

移行先でインスタンスグループの構成が変わり、インベントリにインスタンスグループを設定しないで移行したいときは、`--no-inventory-instance-groups` を付けます。インベントリのインスタンスグループと、「組織のインスタンスグループを使わない」（`prevent_instance_group_fallback`）の設定を書き出しません。外したインベントリと値は、画面の「確かめてほしいこと」と、`manifest.yml` の `removed_inventory_instance_groups` に残ります。移行先では、ジョブはテンプレート、組織、既定のインスタンスグループの順に使います。Mesh ごとに振り分けるときは、移行のあとに移行先の構成に合わせて設定します（テンプレートと組織のインスタンスグループは、これまでどおり書き出し、`mapping.yml` で置き換えます）。

</details>

**秘密の値**

パスワードやトークンなどの秘密の値は、AAP の API からは読み出せません（`$encrypted$` としか返らないため）。そのため、export は秘密の値を書き出さず、代わりに「Vault の変数を参照する式」を書きます。値は、移行先で人が入れます。

| どこに | 何が入るか |
|---|---|
| `04_credentials.yml` などの定義のファイル | 秘密の項目には、値の代わりに Vault の変数を参照する式が入る（例: `"{{ vault_credentials['linux-ssh']['password'] }}"`）。秘密でない項目（ユーザー名、URL など）は、移行元の値がそのまま入る |
| `vault_template.yml` | 入れる必要のある秘密の値の一覧。値はすべて空 |
| 移行先の `vault.enc.yml`（人が作る） | `vault_template.yml` を元に、秘密の値を入れて `ansible-vault` で暗号化したもの |

<details>
<summary>例: export が書き出す定義と、Vault のひな形</summary>

**例**: 認証情報 `linux-ssh`（Machine）、`api-cred`（カスタムの認証情報タイプ）と、Authentication Method `corp-ldap`（LDAP）を移行する場合

export が書き出す `04_credentials.yml`:

```yaml
aap_credentials:
  - name: "linux-ssh"
    credential_type: "Machine"
    organization: "Default"
    inputs:
      password: "{{ vault_credentials['linux-ssh']['password'] }}"   # 秘密の値 → Vault の変数を参照する
      username: "ansible"                                             # 秘密でない値 → そのまま
  - name: "api-cred"
    credential_type: "api-token-type"
    organization: "Default"
    inputs:
      api_url: "https://api.example.com"
      api_token: "{{ vault_credentials['api-cred']['api_token'] }}"
```

export が書き出す `vault_template.yml`（値は空）:

```yaml
vault_credentials:
  linux-ssh:
    password: ""
  api-cred:
    api_token: ""
vault_authenticators:
  corp-ldap:
    BIND_PASSWORD: ""
```

</details>

<details>
<summary>移行先で秘密の値を入れる手順</summary>

移行先で、aap-config の `env/target/` に、秘密の値を入れて暗号化した `vault.enc.yml` を作ります（[bundle](#bundle) で組み立てると、`vault_template.yml` は `env/target/` に入っています）。暗号化していないファイルを残さないよう、ひな形を先に暗号化してから、暗号化したまま編集します。

```
cd aap-config/env/target
cp vault_template.yml vault.enc.yml
ansible-vault encrypt vault.enc.yml               # Vault のパスワードを決めて、暗号化する
ansible-vault edit vault.enc.yml                  # エディターで開き、空の "" に、移行先で使うパスワードやトークンを書く
ansible-vault view vault.enc.yml | grep -n '""'   # 何も出なければ、入れ忘れはない
```

```yaml
# vault.enc.yml を ansible-vault edit で開いたときの中身の例
vault_credentials:
  linux-ssh:
    password: "S3cret-Passw0rd"
  api-cred:
    api_token: "abcd1234..."
  deploy-key:
    ssh_key_data: |                 # SSH の秘密鍵のように複数行の値は、| のあとに字下げして書く
      -----BEGIN OPENSSH PRIVATE KEY-----
      ...
      -----END OPENSSH PRIVATE KEY-----
```

aap-config の playbook は、`env/target/vault.enc.yml` を自分で読みます。適用するときに Vault のパスワードを渡すと、定義のファイルの式が Vault の値に置き換わって AAP に登録されます。移行先の AAP のジョブとして流すときは、「Vault」の認証情報でパスワードを渡します（[移行の手順書](docs/migration-runbook.md)の E-2）。コマンドラインで流すときは、`--ask-vault-pass` を付けます。

```
ansible-playbook playbooks/apply.yml -e aap_env=target --ask-vault-pass
```

</details>

- 秘密として扱う項目は次のとおりです。
  - 認証情報: 認証情報タイプで秘密と定義された入力項目と、API が `$encrypted$` と返した入力項目
  - Authentication Method: 名前に PASSWORD、SECRET、TOKEN、KEY、PRIVATE を含む設定と、値が `$encrypted$` の設定
- 値は、移行元と同じである必要はありません。移行先で使う値を入れます（たとえば、GitLab を移す場合の Source Control の認証情報には、移行先の GitLab のデプロイトークンを入れます）。
- 値を入れ忘れて空のままにすると、aap-config はリソースを作る前に止まり、空の項目の名前（例: 「linux-ssh の password」）を示します。`ansible-vault edit` で値を入れ、push してから、もう一度流してください（[移行の手順書](docs/migration-runbook.md)の D-6）。
- 暗号化していない秘密の値のファイルは、Git にコミットしないでください（aap-config は `vault.yml` という名前のファイルを `.gitignore` で除いています）。コミットするのは、暗号化した `vault.enc.yml` だけです。
- サーベイのパスワードの質問の既定値は、Vault の対象にしていません。export の「確かめてほしいこと」に出るので、移行先の AAP の画面で入れ直してください。

**Jinja2 の式を含む値**

移行元の値に含まれる `{{ }}`（カスタム認証情報タイプのインジェクター、`extra_vars`、ホストの変数など）には、Ansible の `!unsafe` の印を付けます。適用するときに Ansible が式を展開してしまい、移行先に別の値が登録されるのを防ぐためです。Vault の変数の参照には印を付けません。

<details>
<summary>書き出すファイルの一覧</summary>

番号は、適用する順です。

| ファイル | 変数 | モジュール |
|---|---|---|
| `01_organizations.yml` | `aap_organizations` | `ansible.platform.organization` |
| `02_teams.yml` | `aap_teams` | `ansible.platform.team` |
| `03_credential_types.yml` | `aap_credential_types` | `ansible.controller.credential_type` |
| `04_credentials.yml` | `aap_credentials` | `ansible.controller.credential` |
| `05_execution_environments.yml` | `aap_execution_environments` | `ansible.controller.execution_environment` |
| `06_organization_settings.yml` | `aap_organization_settings` | `ansible.controller.organization`（既定の実行環境、Galaxy 認証情報、インスタンスグループ） |
| `07_projects.yml` | `aap_projects` | `ansible.controller.project` |
| `08_inventories.yml` | `aap_inventories` | `ansible.controller.inventory` |
| `09_inventory_sources.yml` | `aap_inventory_sources` | `ansible.controller.inventory_source` |
| `10_hosts.yml` | `aap_hosts` | `ansible.controller.host` |
| `11_groups.yml` | `aap_groups` | `ansible.controller.group` |
| `12_job_templates.yml` | `aap_job_templates` | `ansible.controller.job_template`（サーベイを含む） |
| `13_workflow_job_templates.yml` | `aap_workflow_job_templates` | `ansible.controller.workflow_job_template`（ノードとつながり、承認ノードを含む） |
| `14_schedules.yml` | `aap_schedules` | `ansible.controller.schedule` |
| `15_team_roles.yml` | `aap_team_roles` | なし（下の注を参照） |
| `16_authenticators.yml` | `aap_authenticators` | `ansible.platform.authenticator` |
| `17_authenticator_maps.yml` | `aap_authenticator_maps` | `ansible.platform.authenticator_map` |
| `vault_template.yml` | `vault_credentials`、`vault_authenticators` | 秘密の値のひな形 |
| `mapping_values.yml` | `scm_urls`、`execution_environment_images`、`instance_groups` | 環境によって変わる値の一覧（置き換えの対応表の材料） |
| `manifest.yml` | | 判断の一覧（判断、理由、判断者）、移行元、書き出した日時、plan のサマリー、確かめてほしいこと |

- チームのロールを割り当てるモジュール（`role_team_assignment`）は、対象を ID で指定します。移行先では ID が変わるため、`15_team_roles.yml` には対象の種類と名前を書きます。適用するときに、名前から ID を引きます。
- ホストとグループは、インベントリソースのない通常のインベントリだけを書き出します。インベントリソースで同期しているインベントリは、移行先で同期し直します。
- 手動（manual）のプロジェクトの Playbook のファイルは書き出しません。移行先のサーバーに配置してください。
- 外部の秘密情報管理と連携している認証情報は、その連携を書き出しません。書き出したときに、確かめてほしいこととして表示します。

</details>

### gitlab-export

移行元の GitLab から、移行先で作り直すための定義と、プロジェクトのファイルを書き出します。AAP には接続しません。書き出したものは、[bundle](#bundle) で gitlab-config に入れ、移行先で取り込みます。移行の前に済ませておく調整や準備は、[移行のチェックリスト](docs/migration-checklist.md)にまとめています。

```
# AAP のプロジェクトが使うリポジトリと、指定したリポジトリを書き出す
# （platform/ci-templates と docs/onboarding は例。お客様の環境のパスに置き換える）
python3 -m aapstats --profile source gitlab-export --aap-export export/ --project platform/ci-templates --project docs/onboarding --output-dir gitlab/

# すべてのプロジェクトを書き出す
python3 -m aapstats --profile source gitlab-export --all --output-dir gitlab/
```

> **注意: 共通の CI のリポジトリは、`--project` で必ず指定してください。** 共通の CI のリポジトリは、各プロジェクトの lint と CI の定義をまとめて置くリポジトリです。名前（パス）はお客様の環境で決まります。上の例の `platform/ci-templates` は、検証環境での名前です。
>
> - AAP から使われないため、`--aap-export` だけでは書き出されません。`--all` のときは、指定しなくても含まれます。
> - 移行先の gitlab-config は、このリポジトリが移行先の GitLab にあるものとして lint の設定を置きます。書き出し忘れると、途中で止まります。
> - 移行先の gitlab-config の `settings.yml` の `gitlab_ci_templates_project` にも、同じパスを書きます。最初は `platform/ci-templates` が入っています。

<details>
<summary>結果の例</summary>

```
$ python3 -m aapstats --profile source gitlab-export --aap-export export/ --project docs/onboarding --project platform/ci-templates --output-dir gitlab/
情報: 書き出しています: automation/aap-playbooks
情報: 書き出しています: docs/onboarding
情報: 書き出しています: platform/ci-templates
情報: 書き出しました: /opt/aapstats/gitlab（ファイルの権限は 600）
■ 書き出した定義（/opt/aapstats/gitlab）
+---------------+-------+
| item          | value |
+===============+=======+
| users         |     9 |
| groups        |     3 |
| group_members |     7 |
| projects      |     3 |
+---------------+-------+

■ プロジェクト
+--------------------------+--------------------------+---------------------+------------------------------------------+
| path                     | reason                   | export              | bundle                                   |
+==========================+==========================+=====================+==========================================+
| automation/aap-playbooks | AAP のプロジェクトが使う | 成功（7029 バイト） | 成功（2156 バイト、ブランチとタグ 3 個） |
| docs/onboarding          | 指定                     | 成功（3192 バイト） | 成功（738 バイト、ブランチとタグ 2 個）  |
| platform/ci-templates    | 指定                     | 成功（3399 バイト） | 成功（981 バイト、ブランチとタグ 2 個）  |
+--------------------------+--------------------------+---------------------+------------------------------------------+

■ 確かめてほしいこと（1 件）
+-------------------------------------------------------------+
| message                                                     |
+=============================================================+
| 公開メールアドレス（Public email）が空のユーザーがいます。… |
+-------------------------------------------------------------+
```

</details>

- 接続先とトークンは、プロファイルの `gitlab_url` と `gitlab_token_file` に書きます。トークンは、GitLab の**管理者**のもの（スコープ `api`、`read_repository`）が必要です。ユーザーのメールアドレスを読むことと、プロジェクトのエクスポートに、管理者の権限が要るためです。
- 対象のプロジェクトは、`--aap-export`（`aapstats export` の書き出し先。AAP のプロジェクトが使うリポジトリ）、`--project`（パスを指定。複数可）、`--all`（すべて）を組み合わせて選びます。
- ファイルの権限は 600、ディレクトリの権限は 700 にします。
- 書き出す前に、移行元のユーザーに公開メールアドレス（プロフィールの「Public email」）を設定してください。移行先でインポートすると、GitLab は Merge Request や Issue の作成者を、公開メールアドレスで移行先のユーザーに結び付けます。公開メールアドレスが空のユーザーの作成者は、インポートを実行したユーザーに置き換わります。空のユーザーがいると、`manifest.yml` の「確かめてほしいこと」にユーザー名を出します。設定したときの影響は、[移行のチェックリスト](docs/migration-checklist.md#公開メールアドレスについて)を参照してください。

**書き出すもの**

| ファイル | 内容 |
|---|---|
| `gitlab_users.yml` | ユーザー（ユーザー名、表示名、メールアドレス、状態、管理者か）。root とボットのユーザーは除く。パスワードは書き出せない |
| `gitlab_groups.yml` | グループ（親から子の順）と、グループ単位のメンバー |
| `gitlab_projects.yml` | プロジェクト（ブランチ、ブランチの保護、Merge Request の設定、プロジェクト単位のメンバー、Webhook） |
| `projects/*.tar.gz` | GitLab のプロジェクトのエクスポート。Merge Request、Issue、Wiki なども含む |
| `projects/*.bundle` | git bundle。全ブランチとタグのコードだけ。インポートに失敗したときに使う |
| `manifest.yml` | 書き出しの記録（プロジェクトを選んだ理由、各ファイルの結果、確かめてほしいこと） |

<details>
<summary>オプションの説明</summary>

| オプション | 内容 |
|---|---|
| `--output-dir DIR` | 書き出し先。空か、まだないディレクトリ |
| `--force` | 書き出し先が空でなくても上書きする |
| `--all` / `--project PATH` / `--aap-export DIR` | 対象のプロジェクト（組み合わせ可） |
| `--mode both\|export\|bundle\|none` | プロジェクトの書き出し方。既定は `both`（エクスポートと git bundle の両方）。`none` は定義だけ |
| `--export-timeout SEC` | 1 つのプロジェクトのエクスポートを待つ秒数（既定: 600） |

- git bundle を作るには、`git` コマンドが必要です。git に渡すトークンは、コマンドの引数に載せず、環境変数で渡します。
- Webhook のシークレットトークンは、GitLab の API が返さないため書き出しません。移行先で設定し直してください。
- GitLab のエクスポートの回数の制限に当たったときは、待ってから再試行します。

</details>

### bundle

`export` と `gitlab-export` の書き出しを、gitlab-config と aap-config の雛形に入れて、移行先にそのまま運べるディレクトリを組み立てます。移行元の作業サーバーで実行します。AAP にも GitLab にも接続せず、設定ファイル（プロファイル）も使いません。

```
python3 -m aapstats bundle --export export/ --gitlab gitlab/ --output-dir bundle/ \
    --target-gitlab-url https://gitlab-target.example.com --target-aap-url https://aap-target.example.com
```

組み立てたあとの作業（移行先での値の書き込み、流し方）は、[移行の手順書](docs/migration-runbook.md)に沿って進めます。

**組み立てるもの**

| ディレクトリ | 入るもの | 移行先での使い方 |
|---|---|---|
| `gitlab-config/` | 雛形の playbook、`gitlab-export` の定義（`definitions/`）、プロジェクトのファイル（`imports/`）、移行先の接続先と標準の設定（`env/<環境名>/`） | 移行先の管理サーバーで、ansible-core で流す |
| `aap-config/` | 雛形の playbook、`export` の定義（`objects/`）、移行先の接続先、置き換えの表の下書き（`mapping.yml`）、秘密の値のひな形（`vault_template.yml`） | 値を入れて移行先の GitLab に置き、移行先の AAP のジョブとして流す |
| `manifest.yml` | 組み立ての記録と、移行先で確かめること・書き込むことの一覧（`todo`） | 手順書に沿って片付ける |

**下書きに自動で入れるもの**

- `aap-config/env/<環境名>/mapping.yml` の `scm_urls`: AAP のプロジェクトが読むリポジトリの URL を、移行元の GitLab から `--target-gitlab-url` の GitLab に置き換えます（https と ssh の URL に対応）。移行元の GitLab 以外のリポジトリは置き換えず、`#` を付けた行で示します。
- `mapping.yml` の `credential_inputs`: 移行先の GitLab を読むプロジェクトの Source Control の認証情報を挙げ、`username` を空にします。どのグループのデプロイトークンを使うかを、コメントと「確かめること」に示します。gitlab-config が作るデプロイトークンのユーザー名を、移行先で書き込みます。
- `gitlab-config/env/<環境名>/settings.yml` の `gitlab_deploy_token_groups`: AAP が読むリポジトリのあるグループ（トップレベル）です。gitlab-config が、このグループにデプロイトークンを作ります。
- 実行環境のイメージとインスタンスグループは、移行元の値のまま入れます。移行先で使えるかを確かめてください。

秘密の値は入れません。秘密の値を入れた `vault.enc.yml` は、移行先で作ります（[export](#export) の「秘密の値」を参照）。空の値が残っていると、aap-config はリソースを作る前に止まり、空の項目の名前を示します。

<details>
<summary>結果の例</summary>

```
$ python3 -m aapstats bundle --export export/ --gitlab gitlab/ --output-dir bundle/ --target-gitlab-url https://gitlab-target.example.com --target-aap-url https://aap-target.example.com
情報: 組み立てました: bundle/（記録と、確かめることの一覧は manifest.yml）
■ 組み立てたもの（bundle/）
  gitlab-config: 定義 3 ファイル、プロジェクトのファイル 6 件、デプロイトークンを作るグループ: automation
  aap-config: 定義 17 ファイル、置き換える URL 1 件

■ 移行先で確かめること・書き込むこと（6 件。手順は docs/migration-runbook.md）
  1. gitlab-config/env/target/settings.yml: gitlab_runner_available（Runner があるか）と gitlab_notice_contact（ユーザーへの案内に書く問い合わせ先）を確かめる
  2. gitlab-config/env/target/settings.yml: 共通の CI のリポジトリのパス（gitlab_ci_templates_project）と、lint のジョブの値（gitlab_ci_lint_image、gitlab_ci_lint_fetch、gitlab_ci_lint_rules、gitlab_ci_lint_jobs）を、お客様の環境に合わせる
  3. aap-config/env/target/mapping.yml: 実行環境のイメージ（2 件）を、移行先の AAP が取得できるかを確かめ、場所が変わるなら右側を書き換える
  4. aap-config/env/target/mapping.yml と vault.enc.yml: 認証情報 gitlab-src に、グループ automation のデプロイトークン（gitlab-config の output/deploy_tokens_target.yml）を入れる。username は mapping.yml の credential_inputs に、token は vault の vault_credentials の gitlab-src の password に入れる（GitLab の移行のあと）
  5. aap-config/env/target/mapping.yml: 組織に属さない認証情報の持ち主（aap_credential_default_owner、下書きは user: admin）を確かめる
  6. aap-config/env/target/vault_template.yml を vault.enc.yml にコピーして暗号化し、ansible-vault edit で秘密の値を入れる（移行先で行う）
```

`aap-config/env/target/mapping.yml`（下書き）:

```yaml
aap_mapping:
  # AAP のプロジェクトが読むリポジトリの URL
  scm_urls:
    "https://gitlab-source.example.com/automation/aap-playbooks.git": "https://gitlab-target.example.com/automation/aap-playbooks.git"
  # 実行環境のイメージ。移行先で取得できる場所に変わるなら、右側を書き換える
  execution_environment_images:
    "registry.redhat.io/ansible-automation-platform-25/ee-minimal-rhel8:latest": "registry.redhat.io/ansible-automation-platform-25/ee-minimal-rhel8:latest"
    "registry.redhat.io/ansible-automation-platform-25/ee-supported-rhel8:latest": "registry.redhat.io/ansible-automation-platform-25/ee-supported-rhel8:latest"
  # インスタンスグループ。移行先の名前が違うなら、右側を書き換える
  instance_groups: {}
  # 環境によって変わる、秘密でない入力値（認証情報の名前ごと）。秘密の値は vault.enc.yml に入れる
  credential_inputs:
    "gitlab-src":
      # gitlab-config の output/deploy_tokens_<環境名>.yml の、グループ automation の username を書く（デプロイトークンのユーザー名）
      username: ""
```

</details>

<details>
<summary>オプションの説明</summary>

| オプション | 内容 |
|---|---|
| `--export DIR` | `export` の書き出し先。省くと aap-config を作らない |
| `--gitlab DIR` | `gitlab-export` の書き出し先。省くと gitlab-config を作らない（`--export` と `--gitlab` の少なくとも一方が必要） |
| `--output-dir DIR` | 組み立てる先。空か、まだないディレクトリ |
| `--env NAME` | 移行先の環境名（既定: `target`）。`env/<環境名>/` に設定を置く |
| `--target-gitlab-url URL` | 移行先の GitLab の URL。省くと、接続先と置き換え先に仮の値を入れ、「確かめること」に出す |
| `--target-aap-url URL` | 移行先の AAP の URL。省いたときは同上 |
| `--force` | 出力先が空でなくても作り直す |

</details>

## 任意の設定

### root 権限がない場合はホームに置く

<details>
<summary>手順を表示</summary>

root 権限がなく、`/opt` や `/etc` にディレクトリを作れない場合は、すべてを自分のホームに置きます。設定ファイルを既定の場所（`~/.config/aapstats/config.ini`）に置くので、`AAPSTATS_CONFIG` の指定は要りません。

| もの | 置き場所 |
|---|---|
| 資材 | `~/aapstats` |
| 設定ファイル | `~/.config/aapstats/config.ini` |
| AAP のトークン | `~/.config/aapstats/source.token` |
| ジョブ履歴 | `~/.local/share/aapstats/source.sqlite` |

この置き方では、設定とトークンを自分だけが読めるようにします（権限 600）。ほかのユーザーと共有はしません。ほかのユーザーも使う場合は、各自が同じ手順で自分のホームに置きます。

**1. 資材を置く**（手順 2 の代わり）

```
unzip -q aap_stats-main.zip -d ~
mv ~/aap_stats-main ~/aapstats
```

**2. 設定ファイルを置く**（手順 4 の代わり）

```
mkdir -p -m 700 ~/.config/aapstats
install -m 600 ~/aapstats/config.ini.example ~/.config/aapstats/config.ini
vi ~/.config/aapstats/config.ini
```

`host` に接続先を、`token_file` にトークンのファイルを書きます。自分だけが読む設定なので、`~` を使って書けます。

```
[source]
host = https://aap-source.example.com
token_file = ~/.config/aapstats/source.token
```

**3. トークンを保存する**（手順 5 の代わり）

```
install -m 600 /dev/null ~/.config/aapstats/source.token
read -rs AAPTOK && printf '%s' "$AAPTOK" > ~/.config/aapstats/source.token && unset AAPTOK
```

**4. 実行する**（手順 6 の代わり）

```
cd ~/aapstats
python3 -m aapstats --profile source info
```

**エイリアスと cron の書き方**

資材の場所が `~/aapstats` になり、`AAPSTATS_CONFIG` が要らなくなります。

```
# エイリアス（~/.bashrc に追加）
alias aapstats='PYTHONPATH=$HOME/aapstats python3 -m aapstats'

# cron（crontab -e で追加）
0 2 * * * PYTHONPATH=$HOME/aapstats /usr/bin/python3 -m aapstats --profile source sync >> $HOME/aapstats-sync.log 2>&1
```

</details>

### グループでトークンを読めるユーザーを絞る

<details>
<summary>手順を表示</summary>

ツールが動くために必要なのは、実行したユーザーが設定ファイルとトークンのファイルを読めることだけです。グループは必須ではありません。グループを作るかどうかで、トークンを読めるユーザーの範囲が変わります。

| | トークンを読めるユーザー | 設定ファイルとトークンの権限 |
|---|---|---|
| グループを作らない（手順 4・5 のとおり） | **サーバーにログインできる全ユーザー** | 644（全ユーザーが読める） |
| グループを作る（この手順） | グループに入れたユーザーだけ | 640（持ち主の root とグループだけが読める） |

グループを作らない場合、このツールを使わないユーザーも AAP のトークンを読めるようになり、そのトークンで AAP の API を読めます。サーバーにログインできるのが、ツールを使ってよい人だけであれば、グループを作らなくても問題ありません。そうでなければ、グループを作ることを勧めます。

**グループを作る**

グループへの追加は、そのユーザーが次にログインしたときから有効になります。

```
sudo groupadd aapstats
sudo usermod -aG aapstats <ユーザー名>    # ツールを使うユーザーごとに実行する
```

**設定ファイルを置く（手順 4 の代わり）**

```
sudo install -d -m 750 -g aapstats /etc/aapstats
sudo install -m 640 -g aapstats /opt/aapstats/config.ini.example /etc/aapstats/config.ini
sudo vi /etc/aapstats/config.ini
```

**トークンを保存する（手順 5 の代わり）**

先に権限 640 の空のファイルを作ってから書き込みます。トークンを書き込んでから権限を変えると、その間だけ他のユーザーにも読める状態になるためです。

```
sudo install -m 640 -g aapstats /dev/null /etc/aapstats/source.token
read -rs AAPTOK && printf '%s' "$AAPTOK" | sudo tee /etc/aapstats/source.token > /dev/null && unset AAPTOK
```

すでに手順 4・5 で置いたファイルを絞る場合は、権限を変えます。

```
sudo chgrp aapstats /etc/aapstats /etc/aapstats/*
sudo chmod 750 /etc/aapstats
sudo chmod 640 /etc/aapstats/*
```

</details>

### エイリアスでどこからでも実行する

<details>
<summary>手順を表示</summary>

エイリアスを登録すると、どのディレクトリからでも `aapstats` だけで実行できます。

```
echo "alias aapstats='PYTHONPATH=/opt/aapstats python3 -m aapstats'" >> ~/.bashrc
source ~/.bashrc
aapstats --help
```

エイリアスを使うときは、次の 2 点に注意してください。

- エイリアスが効くのは、ログインして手でコマンドを打つときだけです。シェルスクリプト、cron、`sudo` の後ろでは効きません。cron での書き方は「[cron で定期実行する](#cron-で定期実行する)」を参照してください。
- `-o` で保存するファイルは、資材のディレクトリではなく、コマンドを実行したディレクトリに作られます。

</details>

### cron で定期実行する

<details>
<summary>手順を表示</summary>

AAP 側の古いジョブ履歴は、保持期間（初期値は 120 日）を過ぎると削除されます。`sync` を cron で毎晩実行しておくと、削除される前の履歴を手元に残し続けられます。

cron では、エイリアスと `~/.bashrc` が使えません。そのため、共通の設定ファイルの場所（`AAPSTATS_CONFIG`）と資材の場所を、cron の行の中で指定します。書き方は次の 2 通りです。どちらも、`crontab -e` で各ユーザーの crontab に書きます。

**書き方 1：資材のディレクトリに移動してから実行する**

```
# 毎日 2:00 に、移行元の履歴を取得する
0 2 * * * cd /opt/aapstats && AAPSTATS_CONFIG=/etc/aapstats/config.ini /usr/bin/python3 -m aapstats --profile source sync >> $HOME/aapstats-sync.log 2>&1
```

**書き方 2：移動せず、フルパスで実行する**

`PYTHONPATH` で資材の場所を指定すると、ディレクトリを移動しなくても実行できます。

```
# 毎日 2:00 に、移行元の履歴を取得する
0 2 * * * AAPSTATS_CONFIG=/etc/aapstats/config.ini PYTHONPATH=/opt/aapstats /usr/bin/python3 -m aapstats --profile source sync >> $HOME/aapstats-sync.log 2>&1

# 毎週月曜 7:00 に、移行判定の CSV を日付入りのファイル名で保存する
0 7 * * 1 AAPSTATS_CONFIG=/etc/aapstats/config.ini PYTHONPATH=/opt/aapstats /usr/bin/python3 -m aapstats --profile source report --format csv -o $HOME/aapstats/report-$(date +\%Y\%m\%d).csv >> $HOME/aapstats-report.log 2>&1
```

共通の値を crontab の先頭に書いておくと、各行を短くできます。

```
AAPSTATS_CONFIG=/etc/aapstats/config.ini
PYTHONPATH=/opt/aapstats

0 2 * * * /usr/bin/python3 -m aapstats --profile source sync >> $HOME/aapstats-sync.log 2>&1
```

**cron で気をつけること**

- **`python3` はフルパスで書きます。** cron の `PATH` は最小限（`/usr/bin:/bin`）です。`python3` の場所は `command -v python3` で確かめられます。RHEL では `/usr/bin/python3` です。
- **`%` は `\%` と書きます。** crontab では `%` が改行の意味になるためです。上の例の `date +\%Y\%m\%d` がこれに当たります。
- **`-o` の保存先は絶対パスで書きます。** 書き方 1 で相対パスにすると、資材のディレクトリ（`/opt/aapstats`）に保存しようとして失敗します。一般ユーザーは、資材のディレクトリに書き込めないためです。保存先のディレクトリ（上の例では `$HOME/aapstats`）は、先に作っておきます。
- **ログを残します。** 上の例のように `>> ログファイル 2>&1` を付けると、進捗とエラーが残ります。
- **`sync` の二重起動を防ぎます。** 初回の `sync` は長くかかることがあります。前の `sync` が終わる前に次が始まらないよう、`flock -n` を前に付けておくと安全です。次の例は、crontab の先頭に `AAPSTATS_CONFIG` と `PYTHONPATH` を書いた場合の形です。

```
0 2 * * * flock -n $HOME/.aapstats-sync.lock /usr/bin/python3 -m aapstats --profile source sync >> $HOME/aapstats-sync.log 2>&1
```

</details>

### 資材を更新する

<details>
<summary>手順を表示</summary>

新しい zip を展開し、`/opt/aapstats` を置き換えます。設定ファイル（`/etc/aapstats`）と各ユーザーのジョブ履歴（`~/.local/share/aapstats`）は資材のディレクトリの外にあるため、置き換えても消えません。

```
sudo unzip -q aap_stats-main.zip -d /tmp
sudo rm -rf /opt/aapstats.old && sudo mv /opt/aapstats /opt/aapstats.old
sudo mv /tmp/aap_stats-main /opt/aapstats
```

</details>

### 設定ファイルに書ける項目

<details>
<summary>一覧を表示</summary>

設定ファイルのプロファイル（`[source]` など）に書ける項目です。コマンドのオプションで指定した値が、設定ファイルより優先します。設定ファイルにない項目は、環境変数から読みます。

| 項目 | 内容 | 既定 | 対応するオプション / 環境変数 |
|---|---|---|---|
| `host` | 接続先の URL | （必須） | `--host` / `AAP_HOST` |
| `token_file` | トークンを保存したファイル。共有する設定では絶対パスで書く | なし | `AAP_TOKEN_FILE` |
| `token` | トークンそのもの。ファイルに分けられないとき用で、勧めない | なし | `AAP_TOKEN` |
| `username` / `password` | トークンの代わりに、ユーザー名とパスワードで認証する | なし | `AAP_USERNAME` / `AAP_PASSWORD` |
| `password_file` | パスワードを保存したファイル | なし | `AAP_PASSWORD_FILE` |
| `verify_ssl` | `false` で証明書の検証をしない | `true` | `--insecure` / `AAP_VERIFY_SSL` |
| `ca_file` | 社内 CA の証明書ファイル | なし | `--ca-file` / `AAP_CA_FILE` |
| `api_version` | API の構成（`auto`、`gateway`、`legacy`） | `auto` | `--api-version` / `AAP_API_VERSION` |
| `timezone` | 日時を表示するタイムゾーン | `Asia/Tokyo` | `--tz` / `AAP_TIMEZONE` |
| `timeout` | 1 回の問い合わせを待つ秒数 | 60 | `--timeout` / `AAP_TIMEOUT` |
| `max_workers` | 同時に送る問い合わせの数 | 4 | `--max-workers` / `AAP_MAX_WORKERS` |
| `request_interval` | 問い合わせの最小間隔の秒数 | 0 | `--request-interval` / `AAP_REQUEST_INTERVAL` |
| `unused_days` | `report` で未使用とみなす日数 | 90 | `--unused-days` / `AAP_UNUSED_DAYS` |
| `gitlab_url` | `gitlab-export` で読む GitLab の URL | なし | `AAP_GITLAB_URL` |
| `gitlab_token_file` | GitLab の管理者のトークンを保存したファイル | なし | `AAP_GITLAB_TOKEN_FILE` |
| `gitlab_token` | GitLab のトークンそのもの。ファイルに分けられないとき用で、勧めない | なし | `AAP_GITLAB_TOKEN` |

トークンとユーザー名・パスワードの両方を書いた場合は、トークンを使います。

</details>

### 環境変数で指定する

<details>
<summary>一覧を表示</summary>

設定ファイルの代わりに、環境変数で指定することもできます。

| 環境変数 | 内容 |
|---|---|
| `AAPSTATS_CONFIG` | 設定ファイルのパス（既定: `~/.config/aapstats/config.ini`） |
| `AAPSTATS_DATA_DIR` | ジョブ履歴の保存先のディレクトリ（既定: `~/.local/share/aapstats`） |
| `AAP_HOST` | 接続先の URL |
| `AAP_TOKEN` / `AAP_TOKEN_FILE` | トークン / トークンを保存したファイル |
| `AAP_USERNAME` / `AAP_PASSWORD` | ユーザー名 / パスワード |
| `AAP_PASSWORD_FILE` | パスワードを保存したファイル |
| `AAP_VERIFY_SSL` | `false` で証明書の検証を無効にする |
| `AAP_CA_FILE` | CA 証明書のファイル |
| `AAP_API_VERSION` | API の構成（`auto`、`gateway`、`legacy`） |
| `AAP_TIMEZONE` | 日時を表示するタイムゾーン |
| `AAP_TIMEOUT` / `AAP_MAX_WORKERS` / `AAP_REQUEST_INTERVAL` | 問い合わせの待ち時間 / 同時に送る数 / 最小間隔 |
| `AAP_UNUSED_DAYS` | `report` で未使用とみなす日数 |
| `AAP_GITLAB_URL` / `AAP_GITLAB_TOKEN_FILE` / `AAP_GITLAB_TOKEN` | `gitlab-export` で読む GitLab の URL / トークンのファイル / トークン |

各項目の意味と既定値は「[設定ファイルに書ける項目](#設定ファイルに書ける項目)」を参照してください。

パスワードとトークンは、シェルの履歴に残らないよう、コマンドの引数では受け取りません。

</details>

## テスト

資材のディレクトリで実行します。

```
cd /opt/aapstats
python3 -m unittest discover -s tests -t .
```
