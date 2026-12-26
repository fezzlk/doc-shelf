# doc-shelf

複数のリポジトリに散らばった設計書・図・調査報告を、1つの一覧から探して開くための読み取り専用ページです。

元のファイルを参照するだけで、コピー・登録・データベースはありません。ページを開くたびにフォルダを読むので、ファイルの追加・変更・削除がそのまま反映されます。

## 起動

```bash
docker compose up -d
```

http://localhost:8790 を開きます。外部のCDNやサービスは使いません。

## 載るもの

`REPOS_DIR`（既定は `~/repos`）の直下にある各リポジトリの、次のフォルダが対象です。

| 種類 | フォルダ |
|---|---|
| 設計資料 | `output/docs/`、`docs/` |
| 調査報告 | `output/report/` |
| 提案 | `output/idea/` |

- 一覧に出るのは `.md`、`.html`、`.pdf`、`.drawio`（ダウンロードのみ）です。画像などは、資料から参照されたときだけ表示します。
- 題名は HTML の `<title>`、または Markdown の最初の見出しです。どちらもなければファイル名を使います。
- 日時はファイル名の先頭にある `yyyyMMddHHmmss`、なければ更新日時です。
- Git の worktree とシンボリックリンクは、同じ資料の重複を避けるため載せません。

対象フォルダを変えるときは `app.py` の `AREAS` を編集します。

## 設計書を本番と同期させる

使い続ける設計書は、コードと同じGitで管理します。設計書とコードが同じコミットに入るので、本番のコミットにある設計書が、そのまま本番の設計書になります。

### 1. 対応表を置く

リポジトリに `docs/design.toml` を置き、設計書と、それが説明しているコードを書きます。

```toml
[[documents]]
path = "docs/screens.md"
assets = ["docs/screens/**"]             # 設計書の画像など（任意）
sources = ["src/pages/**", "src/App.tsx"] # この設計書が説明しているコード
```

`*` は1つのフォルダの中、`**` は下のフォルダすべてに当てはまります。

### 2. 直し忘れをCIで止める

```yaml
name: Design docs
on:
  pull_request:
    branches: [main]
permissions:
  contents: read
jobs:
  design-docs:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
        with:
          fetch-depth: 0
      - uses: fezzlk/doc-shelf/check@<コミットSHA>
```

`sources` を変えたのに設計書も `assets` も変えていないPRは失敗します。設計書に影響しない変更なら、コミットメッセージに理由を書くと通ります。理由は、そのコミットまでの変更に効きます。

```
Design-Docs: none（内部の整理だけで、画面は変わらない）
```

手元でも同じ確認ができます（Python 3.11以上）。

```bash
python3 check/design_docs.py --repo ../my-repository
```

実際にマージを止めるには、GitHubで `design-docs` を必須のチェックに設定してください。このチェックが見るのは「設計書も直されたか」までで、内容の正しさは確かめません。

### 3. 一覧に本番の版を出す

`deployments.config.example.json` を `deployments.config.json` にコピーし、リポジトリごとの Cloud Run サービスを書きます。イメージのタグがGitのコミットになっている必要があります。

```bash
bin/install-launch-agent.sh
```

macOSで15分ごとに `gcloud` で本番のコミットを読み、`~/.local/state/doc-shelf/` に記録します。読み取りだけで、認証情報はコンテナに渡しません。

| 表示 | 意味 |
|---|---|
| 本番の版 | 今デプロイされているコミットの設計書 |
| 本番の版（未確認） | 1時間以上、本番を確認できていない。最後に確認した版を出している |
| main の版 | 本番のコミットに、まだこの設計書がない。または本番を特定できない |
| 未デプロイの変更あり | mainの設計書が本番と違う |
| 古い可能性 | 設計書の更新後に、理由なしでコードが変わっている |

## 設定

必要なものだけ `.env` に書きます（`.env.example` を参照）。別の端末から開く場合は、`ALLOWED_HOSTS` にそのホスト名を足してください。

## 安全面

ログイン機能はありません。`127.0.0.1` だけで待ち受けるので、公開範囲は手前のプロキシで制限してください。リポジトリは読み取り専用でマウントし、上のフォルダにある許可した形式のファイル以外は返しません。

## テスト

```bash
docker compose run --rm --no-deps web python -m pytest -q -p no:cacheprovider
```
