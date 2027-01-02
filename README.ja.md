# Noemia — 人と AI の音声対話のための共有思考空間

[English](README.md) | **日本語** | プロジェクトページ: <https://lab.rekimoto.org/projects/noemia/>

Noemia は、AI と声で話しながら、**その会話の概念地図がブラウザ上にリアルタイムで
育っていく**研究プロトタイプです。話題・下位トピック・問い・前提とそれらの関係が、
話しているそばからノードとして現れ、繰り返し触れられると育ち、話が移ると薄れて
消えていきます。AI はあなたと同じ画面を見ています。地図に何が出ているか、
カーソルで何を指しているか、右の棚にどの参照カードがあるか、どの図が開いているかを
知っているので、指しながら「これ」と言えばそのまま通じます。

音声の往復は OpenAI Realtime API で動きます。概念抽出・ウェブ検索・資料の読み込み・
深い推論・作図などはすべて Responses API を使う裏方として別接続で動き、音声は
一切待たされません。

![Noemia の画面: (A) 会話の記録、(B) 概念地図上の論点の箇条書き、(C) 右の棚の関連情報、(D) 右の窓に開いた参照事例](docs/noemia.png)

## デモビデオ

[![Noemia デモビデオ](https://img.youtube.com/vi/pYJF0-ldjwA/maxresdefault.jpg)](https://www.youtube.com/watch?v=pYJF0-ldjwA)

<https://www.youtube.com/watch?v=pYJF0-ldjwA>

## できること

- **育つ概念地図。** 数秒ごとに会話の構造化抽出が走り、小さな差分で地図が更新
  されます。ノードは決定的に統合され、触れられなくなると減衰し、ピンしたものは
  消えません。表示は5種類（ネットワーク / マインドマップ / 右へ展開 / クラスタ /
  箇条書き）。
- **注視の共有。** ノード・箇条書き・参照カードに 0.35 秒カーソルを乗せると、
  「指さし」として AI に伝わります。「この論点」「そのビデオ」「さっきの」が、
  カーソルの下のものに解決されます。
- **話す前に要点を出す。** AI が項目を列挙するときは、先に箇条書きを画面に出して
  から話し始め、いま話している項目が光ります。
- **参照事例の棚。** 関連する論文・デモ・動画が裏で検索され、カードとして並びます。
  カードを押すと論文のページ・図・動画が右の窓に開きます。PDF・URL・文章を画面に
  ドロップすると資料として読み込まれ、AI は図も含めて引用できます。
- **図・表・図解。** AI は説明のために Mermaid の図・表・SVG の図を描き、資料の
  特定の図やページも表示できます。いまの話から離れた表示は下のドックへ移り、
  クリックで戻せます。
- **裏の相談役。** 「じっくり考えて」と頼むと、上位の推論モデルが会話を止めずに
  裏で考えます。「ノートにまとめて」「LaTeX で保存して」でファイルが書き出されます。
- **セッションの記録。** 終了時に Markdown のまとめ・全発話の書き起こし・出来事
  ログ・復元用の地図の状態が保存されます。`--resume last` で続きから再開できます。
- **日本語と英語。** `--lang en` で音声・抽出・画面の表示・プロンプトがすべて
  英語になります。

## 必要なもの

- **macOS**（動作確認済み）とマイク・スピーカー。AI が自分の声を拾わないよう
  **ヘッドホンを強く推奨**します。Linux でも本体は動くはずですが未確認です
  （Word 文書の読み込みだけは macOS の `textutil` を使います）。
- **Python 3.10 以上**（3.13 で開発）。
- **クレジット残高のある有料アカウントの OpenAI API キー**。Realtime API は無料枠では
  使えません（WebSocket が 1013 / `insufficient_quota` で切断されます）。
- ブラウザ: **Google Chrome を推奨**します（開発・動作確認は macOS + Chrome）。
  Node.js もビルドも不要です。UI は静的ファイルで、JavaScript ライブラリは
  `web/vendor/` に同梱してあります。
- 任意: PDF 資料を読むための **poppler**（`pdftotext` と `pdftoppm`）。無いと PDF が
  読めないだけで、他は動きます。

### 稼働環境とブラウザについての注意

| 項目 | 状況 |
|---|---|
| macOS + Chrome | 動作確認済みの構成。この README とマニュアルに書いてあることはすべてこの構成で動きます |
| Safari / Firefox / Edge | UI は動くはずです（新しめのバージョンが必要。CSS に `:has()` と `backdrop-filter` を使っています）が、日常的には確認していません。動画の自動再生の規則はブラウザごとに異なります |
| Linux | 本体（PortAudio による Python 側の音声・Realtime API・ブラウザ UI）は動くはずですが未確認です。Word 文書の読み込み（`textutil`）と Zoom チャットへの投稿（`osascript`）は macOS 専用です |
| Windows | 未確認です。Windows 固有のコードはありませんが、PortAudio のデバイス扱いとヘッドレス Chrome の探索は検証していません |
| ウェブページ・画面の撮影（`look_at_screen`、埋め込み不可のページのプレビュー） | `noemia.py` を動かすマシンに **Google Chrome または Chromium** が必要です（`PATH` と `/Applications/Google Chrome.app` を探します）。無ければこの機能だけが省かれ、他は壊れません |
| `--frontend webrtc` | 音声がブラウザ側の WebRTC で動くため、`getUserMedia` の使えるブラウザ（Chrome 推奨）で、かつ**セキュアコンテキスト**から開く必要があります。`http://127.0.0.1:8765` / `localhost` は可。別のマシンから素の HTTP で開くとブラウザに拒否されます |
| マイクの許可 | macOS では、`noemia.py` を動かしているターミナルアプリ（Terminal・iTerm・VS Code など）に対してマイクの使用許可を一度求められます。`--frontend webrtc` ではブラウザ側が求めます |
| 画面の大きさ | 横 1,400 px 程度以上のノート PC・外部ディスプレイで、ウィンドウを最大化して使う前提です。狭いウィンドウでは左パネル・地図・棚が窮屈になります。モバイル向けのレイアウトはありません |
| 音声デバイス | 内蔵マイク＋スピーカーだと AI が自分の声を拾います。ヘッドホンを使うか、`--echo-cancel half` / `aec` を指定してください。デバイス一覧は起動時に一度だけ読むので、ヘッドセットは起動前に繋いでおいてください |
| ネットワーク | 外向きは `api.openai.com` への HTTPS / WSS だけです。UI サーバは既定で `127.0.0.1` だけで待ち受けます。`--ui-host 0.0.0.0` にすると認証なしで LAN に公開されるので、信頼できるネットワークだけで使ってください |

## インストール

```bash
git clone https://github.com/rkmt/noemia.git
cd noemia
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 任意: PDF 対応（本文と、図を読むためのページ画像）
brew install poppler
# 任意: ウェブページをドロップしたときの HTML 抽出をきれいにする
pip install beautifulsoup4
```

Python の依存は `sounddevice` / `websockets` / `aiohttp` / `numpy` の4つだけです。

## OpenAI API キーの設定

Noemia は環境変数 **`OPENAI_API_KEY`** からキーを読みます。設定されていないと
`OPENAI_API_KEY is not set.` と表示して終了します。秘密情報はこのキーだけで、
`theme.yaml` にもリポジトリ内のどのファイルにも書きません。

次のどれかで設定してください。

**方法1: その場で export（一時的）**

```bash
export OPENAI_API_KEY='sk-...'
python3 noemia.py
```

**方法2: `.env` ファイル（普段使いにお勧め）**

```bash
cp .env.example .env
# .env を開いて sk-... を実際のキーに置き換える
```

Noemia は `.env` を**自動では読み込みません**（`python-dotenv` に依存していません）。
実行前に環境変数へ流し込んでください。

```bash
set -a; source .env; set +a
python3 noemia.py
```

`.env` は `.gitignore` に入っているのでコミットされません。

**方法3: シェルの設定ファイル（恒久的）**

```bash
echo "export OPENAI_API_KEY='sk-...'" >> ~/.zshrc
source ~/.zshrc
```

キーが有効か確かめるには:

```bash
curl https://api.openai.com/v1/models -H "Authorization: Bearer $OPENAI_API_KEY" | head -c 300
```

キー以外の設定（モデル・言語・声・推論量）は環境変数ではなく `theme.yaml` に
書けます（[設定](#設定) を参照）。

## 起動

```bash
python3 noemia.py
```

音声セッションと可視化サーバの両方が立ち上がり、ブラウザで
`http://127.0.0.1:8765/` が開きます。あとは話しかけるだけです。発話の切れ目は
サーバ側の VAD が検出し、AI の発話中でも話し始めれば AI は止まります。終了は
`Ctrl-C`、またはヘッダの「**セッションを終了**」でまとめを作って保存します。

よく使う起動のしかた:

```bash
python3 noemia.py --lang en                 # すべて英語で
python3 noemia.py --voice marin             # AI の声を変える
python3 noemia.py --document paper.pdf      # 資料を読み込んだ状態で始める
python3 noemia.py --resume last             # 直近のセッションの続きから
python3 noemia.py --no-ui                   # 音声だけ（ブラウザなし）
python3 noemia.py --echo-cancel half        # ヘッドホン無し（内蔵マイク＋スピーカー）
```

### 音声フロントエンド（`--frontend`）

| 値 | 実体 | 向いている場面 |
|---|---|---|
| `realtime`（既定） | Realtime API の `gpt-realtime-2` | **画面と道具を使う共同作業。** AI 自身が検索・資料の読み直し・図の表示・図解・表・ファイル保存・裏の相談役などのツールを呼べ、画面写真や PDF のページ画像も受け取れます。 |
| `live` | GPT-Live（`v1/live/sessions`。音声は Python 側） | 間の取り方がもっとも自然で、日本語の声（`shida` / `harema`）が選べます。モデルはツールを呼べないため、「再生して」「閉じて」「図にして」「レポートにまとめて」だけは依頼文から検出して裏方へ流します。 |
| `webrtc` | GPT-Live（音声はブラウザ側） | Python 側に音声デバイスが無いサーバー・ブラウザ構成。エコーはブラウザが処理します。 |

```bash
python3 noemia.py --frontend live --live-voice shida
```

## 画面の使いかた

詳しい **[ユーザーマニュアル](docs/MANUAL.ja.md)** に、声の使いかた・カーソルの
ホバー・クリックでのピン・地図のスクロールとズーム・右の窓と図の拡大・ドックへの
しまい方と戻し方・右の棚の見かた・声で頼めること・資料のドラッグ＆ドロップ・
`theme.yaml` の設定をまとめてあります。ここでは要点だけ。

ブラウザが開いたら**マイクに向かって話すだけ**です。あなたが話し始めると AI は
即座に止まり、AI があなたに割り込むことはありません。

**ヘッダ（左から）**

| 表示/操作 | 意味 |
|---|---|
| 話題 | いまの議論の中心（地図の黄色いノード） |
| 👁 | カーソルで指しているもの（AI に伝わっている注視） |
| 推論量 低/中/高 | 音声モデルの考える深さ。上げるほど賢く、話し始めが遅くなります |
| 🎤 | 自分のマイクをミュート。AI には「ミュート中」と伝わるので「聞こえていますか」とは訊きません |
| ⏸ | AI の声の一時停止。字幕・地図も一緒に止まり、続きから再開。あなたが話し始めると自動で解除 |
| 地図の描き方 / 自動フィット / 全体表示 | 地図の表示（ネットワーク / マインドマップ / 右へ展開 / クラスタ / 箇条書き）と視点の操作 |
| 0:00 | 経過時間 |
| セッションを終了 | まとめを作って保存し終了（もう一度押して確定） |

**マウスとキーボード**

| 操作 | 効果 |
|---|---|
| ノード・箇条書き・カードに 0.35 秒カーソルを乗せる | 指さしとして AI に伝わる。「これ」が通じる |
| ノード・箇条書きをクリック | 📌 ピンのトグル（減衰せず、まとめに必ず入る） |
| URL 付きノードをダブルクリック | 元の資料・ページを開く |
| 参照カードをクリック | 動画はその場で再生 / ページ・図は右の窓に表示 |
| ノード・グループ枠を右クリック | 下のドックへしまう。ドックのチップをクリックで戻す |
| 右の窓の ⇣ | 開いている図・表・動画をドックへしまう（✕ / `Esc` は閉じて捨てる） |
| ファイル・URL・文章をドロップ / ペースト | 資料として読み込む |
| `+` / `-`、矢印キー | 地図のズームとスクロール |

**AI への頼み方**

| 言い方 | 起きること |
|---|---|
| 「〜について調べて」 | ウェブ検索が裏で走り、結果が会話と右の棚に届く |
| 「その論文を読んで」 | 棚の論文を全文読み込む |
| 「Figure 1 を見せて」「3ページ目を出して」 | 資料の図・ページを右の窓に表示 |
| 「図にして」「表にして」 | AI が Mermaid の図・表を作って表示 |
| 「そのビデオを再生して」 | 画面内で再生（指しているものが最優先） |
| 「ビデオを消して」「さっきの図を戻して」 | 右の窓を閉じる / ドックの表示を戻す |
| 「じっくり考えて」 | 上位の推論モデルが裏で考える |
| 「ノートにまとめて」「関連研究を LaTeX で保存して」 | セッションのフォルダにファイルを書き出す |

**セッションを終えると** `sessions/日時/` に `summary.md`（まとめ・ピンした論点・
実際に見た事例・AI の図表）、`transcript.md`、`log.md`、`thoughtspace.json`
（`--resume` 用）、書き出したファイルが残ります。

## 設定

`theme.yaml` に起動設定と画面の見た目をまとめて書けます。書いた項目だけが既定値を
上書きします（コメントは英語です）。

- `session:` フロントエンド・音声モデル・推論量・言語・通知音・図のスタイル・
  沈黙の扱い
- `models:` 裏方それぞれのモデル（抽出・資料・要約・検索・執筆・深い推論・影の
  思考・作図）
- `voices:` フロントエンドごとの AI の声と通知の声
- `header:` `colors:` `key_points:` `transcript:` `references:` `graph:` など
  各ペインのフォント・サイズ・色

優先順位は **コマンドライン引数 > `theme.yaml` > 環境変数 > 組み込みの既定値**。
画面の設定はブラウザの再読み込みで、session・models・voices は再起動で反映されます。
別のファイルを使うには `--theme other.yaml`。

全オプションは `python3 noemia.py --help` で見られます。よく触るもの:

| オプション | 既定値 | 意味 |
|---|---|---|
| `--lang` | `ja` | `en` で全体が英語に |
| `--frontend` | `realtime` | `realtime` / `live` / `webrtc`（上記） |
| `--model` | `gpt-realtime-2` | realtime の音声モデル |
| `--voice` | `cedar` | realtime の声 |
| `--reasoning-effort` | `low` | 初期の推論量。ヘッダで変更可 |
| `--document PATH_OR_URL` | — | 前提資料を読み込む（複数可） |
| `--resume last` | — | 直近のセッションの続きから |
| `--extract-model` | `gpt-5.4-mini` | 概念抽出のモデル |
| `--no-search` / `--no-auto-related` | — | ウェブ検索を止める / 関連研究の自動検索だけ止める |
| `--echo-cancel` | `off` | スピーカー利用時の `half`（AI の発話中はマイクを閉じる）/ `aec`（要 `speexdsp`） |
| `--ui-port` | `8765` | 可視化サーバのポート |
| `--sessions` | `./sessions` | セッションの保存先 |

## トラブルシューティング

- **WebSocket が 1013 / `insufficient_quota` で切れる。** 残高が無いか無料枠です。
  Realtime API には有料アカウントが必要です。
- **`OPENAI_API_KEY is not set.`** 実行するシェルでキーを export するか、先に
  `set -a; source .env; set +a` を実行してください。
- **内蔵マイク＋スピーカーで音がとぎれる。** ヘッドホンを使うか、
  `--echo-cancel half` を付けてください。
- **PDF が読めない / 図について答えられない。** poppler を入れてください
  （`brew install poppler`）。図を読むためのページ画像は `pdftoppm` が作ります。
- **AI が検索しない。** `--no-search` を付けていないか、アカウントで Responses API の
  `web_search` ツールが使えるかを確認してください。
- **更新したのに画面が変わらない。** ブラウザのページを再読み込みしてください。
- **Ctrl-C で止まらない。** もう一度押すと即座に終了します。

## ファイル構成

```
noemia.py          音声エージェント本体と全ブリッジ（音声・検索・資料・執筆・相談役・作図・セッション制御）
live_frontend.py   GPT-Live フロントエンド（--frontend live / webrtc）
orbital2.py        Orbital2（ダイヤル＋ジョイスティック）の入力（任意）
thoughtspace/      概念グラフ・抽出・エンジン・ウェブサーバ・検索・資料・セッション保存
web/               ブラウザ UI（静的。ライブラリは vendor/ に同梱）
prompt_ja.txt      音声エージェントの人格・話し方（日本語）
prompt_en.txt      同・英語（--lang en で使用）
theme.yaml         起動設定と画面テーマ
requirements.txt   Python の依存
docs/              ユーザーマニュアル（MANUAL.ja.md / MANUAL.md）
test_*.py, test_*.js, verify_*   テストと検証ツール（下記）
replay_session.py  --record で記録したセッションをブラウザで再現（API 不要）
replay_demo.py     台本の会話を可視化に流す検証ツール（マイク不要）
```

## 開発・テスト

どのテストもマイクは要りません。API を使うのは印を付けたものだけです。

```bash
python3 test_graph.py        # 概念グラフ: 統合・減衰・ピン・要点
python3 test_engine.py       # タイミング: いつ画面へ届くか・字幕の同期・各ブリッジ
python3 test_documents.py    # 資料の読み込み・図の切り出し・show_figure / consult の契約
python3 test_live_shim.py    # GPT-Live の翻訳シム
python3 test_orbital2.py     # Orbital2 のパケット解釈
node test_mindmap.js         # 板書系レイアウト（マインドマップ・右へ展開・クラスタ・箇条書き）
node verify_layout.js --latest 8                                  # 保存済みセッションでの配置の検証
node verify_motion.js testdata/motion-fixture.jsonl --hold=5 --check   # 画面の動きの回帰ゲート
python3 verify_graph.py sessions/<dir> --rebuild                  # 書き起こしからグラフを再構築（API を使う）
python3 replay_demo.py --speed 3 --no-browser                     # 台本の会話を再生（API を使う）
```

## 引用

プロジェクトページ: <https://lab.rekimoto.org/projects/noemia/>

研究で Noemia を使われる場合は、次を引用してください。

```bibtex
@inproceedings{Rekimoto2027Noemia,
  author    = {Jun Rekimoto},
  title     = {Noemia: A Shared Thought Space for Asymmetric Multimodal Grounding in Human--AI Voice Dialogue},
  booktitle = {Proceedings of the 2027 CHI Conference on Human Factors in Computing Systems},
  series    = {CHI '27},
  year      = {2027},
  month     = may,
  publisher = {ACM},
  address   = {New York, NY, USA},
  location  = {Pittsburgh, PA, USA}
}
```

プレプリント: <https://arxiv.org/abs/2612.49550>

## ライセンス

[LICENSE](LICENSE) を参照してください。
