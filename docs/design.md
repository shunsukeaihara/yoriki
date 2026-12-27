# Yoriki — 社内AI Agent基盤 設計企画書

作成日：2026年10月2日  
更新日：2026年12月27日  
版：0.95 設計案  
対象：サービス企画、開発、運用担当

プロダクト名はYoriki（よりき）とする（0.16でYuhitsuから変更）。同名の製品・サービスがあることは承知の上で、検索での見つけやすさは重視しない。名称の商標・ドメイン等の確認は本設計の対象外とする。

主な改訂内容と、各版で決めたことは§15を参照。

## 1 目的と基本方針

社員が業務用AI Agentを共通の社内Webサービスから利用できる基盤を構築する。各自がAPIキー、プロンプト、スクリプト、外部連携を持ち、保守担当が不明なツールが増える状況を防ぐ。管理者がSkill、Connector、資料、権限、利用量を一元管理し、社員は許可された機能を使う。

初期構成はNuxt、Django/DRF、PostgreSQL、Django Q2のQCluster、Dockerによる実行環境とする。Docker Composeで単一ホストに展開する。実行件数が少ない前提で、Redis、専用Workflow基盤、Kubernetesは初期必須としない。

エージェントはYorikiの標準のハーネス1つだけとし、業務ごとの手順・資料・使うTool・Connectorは Skill にまとめる。誰が使え、誰が直せるかはSkillの範囲で決める（[authorization.md](authorization.md)）。コマンドを動かす実行環境（Runtime Profile）はSkillではなくRunの単位で決める（§7.3）。Pluginはサーバーに配備する拡張（起動・通知・保存・Channel・Connector等）とし、共通Registryへ登録して、契約に適合する実装を選択できるようにする（§3.1）。LLMによる判断やプロンプトの指示とは独立して、サーバーと実行環境が権限を強制する。

社員は会話で業務を依頼し、エージェントは必要に応じてLinuxコマンド、Pythonコード、文書処理CLIを使う。また「この手順をSkillにして」「今後はこの基準で処理して」と依頼することで、エージェントにSkill自体を作成・修正させる。Skillの編集と公開はユーザーの権限内で自動実行でき、毎回人の承認を必須にはしない。

社員向けの基本UXは、人間がパイロットを担うチャット型とする。人間が目的、業務上の判断、修正条件、継続的なルール変更を決め、エージェントが許可された範囲で方法の選択と実作業を進める。コマンド、ライブラリ選択、通常のエラー修正ごとの承認を標準フローにはしない。会話を継続的な作業場所とし、その中で非同期のRunが進む構成にする。

チャットやWebhookをTrigger Pluginとして実装し、共通の実行要求から同じRunを作成する。タスクは「起動方法・プロンプト・使うSkillとモデル・通知方法と通知先」を設定する。作業完了の通知と結果・成果物の受渡しはNotification Pluginと、タスクに書く任意の通知の書き方を組み合わせる。請求書チェックは経理用Zap、営業資料作成は営業用の通知先という使い分けを維持し、初期は一つのタスクに最大一つの結果通知設定・通知先とする。

自動実行でも人間の判断が必要になったら、フローに指定したTeams・Slack・Discordのチャネルへ質問を出す。チャネル参加者の誰でも、そのスレッドに返信すれば同じRunを再開でき、追加の質問、回答受付、節目の進捗、完了報告も同じスレッドへ集約する。フローの定義はTask Definition、一回の実行はRunとして扱い、新たなパイプライン実行エンジンは設けない。

添付、成果物、Skillのマスター、Workspace snapshot、復元用wheel等はStorage Backendを介して保存する。保存先とWorkspaceの退避方式は基盤管理者がセットアップ時に選び、業務プロンプトやタスクごとに指定する必要はない。ローカルファイルシステムとS3を初期の差替え候補とする。

共通のSandbox実行イメージは公開Docker Hubで配布する。Skill本文はPostgreSQL、社内資料はArtifact Storeで管理し、イメージから独立して更新する。日常の業務ルール変更ではイメージの再ビルドを必要としない。

Skillは指示文に加え、その業務で使うファイル一式を保持できる。業務ルールのMD、顧客名寄せ等のCSV、資料作成用のPPTXテンプレートをSkillへ紐づけ、実行時に固定版を参照する。社員は会話からファイルの編集・追加・置換を依頼でき、権限の範囲で次回以降の実行へ反映できる。

将来はWorkerを別ホストに追加できるよう、永続データにホスト上の絶対パスを保存せず、RunとExecution Attemptを分離する。分散実行とは複数のRunをWorkerへ配分することを第一段階とする。単一Runを複数Workerで協調実行する機能は初期対象外とする。

## 2 要件と対象範囲

| 項目 | 要件 |
|---|---|
| 社員向けUI | 会話を開始し（使うSkill・Connectorは `/`・`@` で指定するか、エージェントに任せる）、依頼、添付、追加指示、結果確認、続行、取消を行う |
| 人間の関与 | 目的と業務判断を人間が担い、実行方法や通常の修正はエージェントに任せる |
| 実行中の会話 | 作業中の発言と確認への回答を受け付け、反映状態を表示する |
| 作業と成果物の表示 | 現在の作業を表示し、添付と成果物を会話とは別の一覧から開ける |
| 管理画面 | 基盤の管理：Connector・出口と接続、入口の一覧（見るだけ。入口はタスクの画面で作る）、システムのSkill・タスク、モデル設定と既定、Runtime Profile、ユーザー・部門・SSO、クオータの設定。部門・全社のSkill・タスクの編集・公開は業務画面で行う（authorization.md §7.3） |
| 会話によるSkill更新 | エージェントがSkillを作成・修正・試行・公開できる。対象範囲と操作はユーザー権限で制御する |
| Skillの参照ファイル | SkillごとにMD、CSV、PPTX等を保持し、原本・用途・版を管理して参照できる |
| マスターデータ更新 | エージェントへ編集を依頼するか、チャット添付を指定ファイルの新しい版として置換できる |
| ファイルの利用目的 | 今回の入力、今回だけの参照差替え、次回以降のSkill資料更新を区別する |
| コマンド不要のSkill | 指示文・判断基準・出力形式だけのSkillを実行・更新できる |
| 非同期実行 | ブラウザを閉じても実行を継続し、後から結果を確認できる |
| 起動Plugin | チャット・Webhook等を共通の実行要求へ変換し、起動方法をタスク設定で切り替える |
| 通知Plugin | 作業完了と結果・成果物の通知を共通イベントから配信し、通知方法を切り替える |
| 通知の書き方 | 要約・整形・成果物選択の手順をタスクに書き（タスクの版に含む）、実際の配信は許可されたAdapterで行う |
| タスク別通知 | タスクごとに結果通知設定・通知先を選び、実行と配信の履歴・再試行を分離する |
| フロー別の対話先 | Teams・Slack・Discord、接続先の組織・チーム・サーバー・チャネルをフローごとに指定する |
| チャネルの参加者による対応 | チャネルの誰でも回答・停止でき（追加指示を出せるのは、そのRunを起動した本人だけ。入口から起動したタスクのRunは追加指示を受け付けない。authorization.md §6）、個別の回答者登録やアカウント紐付けを不要とする |
| スレッドでの再開 | 質問へのスレッド返信を同じRunへ取り込み、待機中に解放したWorkerを再確保して再開する |
| スレッドの継続利用 | 一回の実行につき同じスレッドを完了まで使い、再質問やWorker再起動で新しいスレッドを作らない |
| 保存Plugin | 添付・成果物・マスター・snapshot等を同じ保存契約で扱い、セットアップ時にローカル／S3等を選ぶ |
| 作業環境の退避 | 作業ファイルと環境定義をCheckpointに対応させ、Worker解放後に復元できる |
| 利用量 | 部門・システムの枠の月の予算（§9.1）、実行回数、同時実行数、Runごとの上限を管理する |
| ファイルアクセス | 添付と、使うSkillに紐付いた資料だけを作業環境に展開する |
| コマンド実行 | Linuxコマンド、Python等を隔離環境で利用できる |
| Pythonライブラリ追加 | 管理Toolを通じて依存関係を取得し、Run専用環境へオフラインで追加できる |
| イメージ配布 | 公開Docker Hubの共通イメージをdigestで固定して利用する |
| 通信 | Sandboxのネットワークを無効化し、LLM・package取得・結果通知・外部データ接続（Connector）は管理された経路で行う |
| LLM選択 | 管理画面で登録したモデル設定から、会話とタスクでモデルを直接選ぶ。effortはモデルごとの値を使い、自動で上げ下げするのはeffortだけ。モデルの切り替えは利用者が明示したときだけで、障害時は会話なら利用者に切り替えを求め、タスクならエラーを通知する（§4.8） |
| 外部データ | 社内DB・SharePoint等へControl PlaneのConnectorを介して接続し、Connectorの境界（公開する表・操作）で許可した操作だけを使う（§4.9） |
| 認証 | 社員は社内SSO（OIDC）でYorikiにログインし、ログイン状態をセッションCookieで保つ。SSOのない導入先では、Yorikiのアカウント（基盤管理者が招待し、本人がパスワードを設定する）でログインする。前段に認証プロキシがあっても、Yoriki自身でログインする（§10.0） |
| 履歴と再開 | メッセージ、実行イベント、利用バージョン、成果物、再開状態を保存する |
| 運用 | 中間生成物を自動削除し、停止Workerや孤立コンテナを回収する |
| 将来の拡張 | 共通の実行・保存契約を使ってWorkerサーバーを追加し、同じ私設ネットワーク内の別ホストでの実行を可能にする |

MVPは社内文書・表計算・PDF等の分析や作成、会話によるSkillの改善、チャット／Webhookの起動Plugin、画面内／Webhook・Zapierの通知Plugin、Teams・Slack・Discordの双方向Channel Plugin、ローカル／S3のStorage Backend、ファイルsnapshotによる退避・復元、社内DB（PostgreSQL・MySQL・SQL Server）を読取り専用で照会するデータソースのConnectorを対象とする。SharePoint・Google Drive・MCPサーバー・Web検索とWeb取得へのConnectorは初期段階の後に追加する。定時実行等の別経路は同じ拡張契約へ追加できるようにするが（タスクの出口としてのメールの送信は持たない。authorization.md §5.5）、すべてのAdapterを初期実装する必要はない。実行コードを持つPluginは基盤管理者が配備時に導入する。利用者やエージェントによる管理サーバー上への任意コードの動的導入、Sandboxからの直接通信、未登録の相手への外部送信は対象外とする。エージェントがそのRunで使うスクリプトをSandbox内に生成することは許可する。

## 3 エージェントとSkillのモデル

### 3.1 各要素の責任

「エージェント」は、Yorikiの標準のハーネス（Runner。§4.8）だけを指す。エージェントは1種類で、業務ごとの振る舞いはSkillで与える。業務ごとのエージェントの設定（どのSkill・モデル・予算を使うかを束ねたもの）は持たない。「Plugin」は、サーバーに配備する拡張（起動、通知、保存、作業ファイルの退避、Channel、Connector）だけを指す（§3.11）。Skillを束ねて配る単位としてのPluginは持たない。

| 要素 | 責任 | 例 |
|---|---|---|
| エージェント | 標準のハーネス。依頼とSkillに従い、許可されたToolで作業を進める。1種類だけ | — |
| Skill | 手順、判断基準、入出力の形、選ぶための説明、使うTool、資料、Connector、必要な能力をまとめる。範囲（個人・部門・全社・システム）で誰が使え、誰が直せるかが決まる。エージェントによる編集も可能 | 書類確認手順と項目マスター、資料作成手順とPPTXテンプレート |
| Tool | サーバー側で実行する操作と権限境界を定める | shell、install_python_packages、update_skill_draft |
| Resource / ResourceVersion | ファイルの論理IDと不変の原本・hash・版を管理する | 顧客マスターCSVの第4版 |
| SkillAssetBinding | Skill内のファイル名・用途とResource Versionを結び付ける | customer-master、presentation-template |
| Resource Collection | 複数のSkillで使う業務資料の集合を管理する | 社内共通用語集、料金基準 |
| Runtime Profile | 承認済みの実行イメージと資源上限を定める。Skillごとには持たず、Runの単位で決める（基盤管理者が既定を1つ決める。§7.3） | Pythonと文書処理ツールを含む環境 |
| Task Definition | エージェントフローの定義。起動Binding、プロンプト、使うSkill、モデル、対話Binding、結果通知Bindingを定める | 請求書チェックの自動実行設定 |
| Plugin | サーバーに配備する拡張。起動・通知・保存・退避・Channel・ConnectorのAdapterを登録する。基盤管理者が導入する | Webhook起動、Zapier通知、Teams、社内DBのConnector |
| Channel Plugin / Interaction Binding | 受信・送信Adapterをまとめ、チャットツール・チャネル・スレッド方針を設定する | Teamsの経理チャネルで質問・回答 |
| External Thread Binding | 一つのRun・Conversationと外部スレッドの対応を永続管理する | 請求書チェックRunとSlackの特定スレッド |
| Trigger Adapter / Binding | 起動元を共通要求へ変換する実装と、タスクごとの接続設定 | Webhook Adapterと経理用受信endpoint |
| Notification Adapter / Binding | 共通イベントを配信する実装と、通知の書き方・イベント・内容・宛先の設定 | Zapier通知、画面内通知 |
| Destination | 通知先の識別子・接続情報・Secret参照・利用可能scopeを管理する | 経理用Zap、ユーザーの通知欄 |
| Storage Backend | ファイルbytesの保存・取得・削除を共通契約で実装する | Local Filesystem、S3 |
| Workspace Persistence Adapter | 作業ファイルをsnapshotへ退避し、別Attemptへ復元する | ファイルsnapshot方式 |

**SkillとConnectorの選び方**：会話では、社員がSkillやConnectorを明示して依頼できる（Skillは入力欄の `/` か一覧から、Connectorは `@` で指定する。例：「/請求書の照合 この3件を確認して」「@社内DB の先月の発注を出して」）。明示しなくてもよく、エージェントが依頼と、セッションの権限で使えるSkill・Connectorの名前と説明から、合うものを判断して使う。エージェントに見せる一覧は、利用者の権限で使えるものだけに絞る。自動実行では、Task Definitionが使うSkill・Connectorを指定する。どの指定も使用の指示で、アクセス範囲はSkill・Connectorの範囲と権限モデルだけで決まる（authorization.md §1の8）。

Skillの選択や読込み自体は権限を増やさない。Skillを通しても通さなくても、Tool・資料・Connectorの利用は、ユーザー、Skill、Run、対象Resource・Connectorの許可をサーバー側で再検証する（機密のフラグが付いたConnectorはローカルLLMのモデルを使う会話・タスクにだけ使える。§4.9.1）。

### 3.2 バージョンと公開

権限を持つユーザーと、そのユーザーの依頼を受けたエージェントはDB上のSkill Draftを編集できる。Publish時に不変のSkill Versionを作成する。Skill Versionは、本文、使うTool、SkillAssetBinding（マスター・テンプレート等の資料の版）、Resource Collectionの版、使うConnectorと操作・表（明示する場合。要件の宣言で、使える範囲は利用者・タスクの権限で決まる。§4.9.1）、機密のフラグ（§4冒頭）、入出力の形、必要な能力（Tool呼出し、画像入力等）を固定して持つ。公開済みの本文や参照先を直接書き換えない。

ファイルだけを更新する場合も、新しいResource Versionを参照するSkill Versionを発行する。Skill本文が同じでも、どのファイルを使う版かを一意に記録する。本文・複数ファイルをまとめて変更する場合は、一つのSkill Draftから整合した組合せとして公開する。

Skillは範囲（個人・部門・全社・システム）ごとに公開する（§3.6）。会話は読み込むときの最新の公開版を使い、読み込んだ版はRunの中で固定する（次のRunや、作業中の発言で `/` で指定したときは、その時点の最新の公開版を読み込む）。タスクは版を固定し、版を上げるのはタスクの変更として、タスクを管理できる人が行う（ライブラリの依存と同じ。authorization.md §5.4）。Run開始時（作業中の発言で指定されたものは取り込むとき）に、指定されたSkill（`/` やTask Definitionで指定したもの）を具体的なSkill Versionへ解決し、Skill Version、資料版、モデル設定の版とeffort、image digestを実行Manifestへ固定する。Connectorは、タスクでは使うよう指示するConnectorを定義に持つが、使えるかどうか（所属・範囲・停止）は固定せず、操作のたびに判定する（authorization.md §6）。

タスクのRunでは、定義で指示したSkillは固定した版を使う（authorization.md §5.4）。エージェントが実行の途中でSkillを読み込む場合は、会話でもタスクでも、最初に使う前に、そのSkillをその時点の公開範囲の最新の公開版（Skill Version）へ解決し、資料版・必要な能力と合わせてRunのManifestへ追記する。追記は、能力と権限の確認と同じDB transactionで確定し、RunEventに記録してから読み込む。一度追記した版は変えず、同じRunの再試行・入力待ちからの再開では、追記済みの版と資料を使う（途中でSkillが公開し直されても切り替えない）。Manifestには、Run開始時に固定したものと実行中に追記したもの（追記の順序と時刻）を区別して残す。

実行中のRunで使っているSkillを最新の公開版へ切り替えたい場合は、利用者が発言で `/` で指定し直す。この発言を取り込むときに、そのSkillをその時点の公開範囲の最新の公開版へ解決し直し、権限・必要な能力・機密の制限を確かめ直してから、新しい版をManifestへ追記する。前の版の記録は消さず、どの時点で切り替えたかをRunEventに残す。切り替えた後の手順から新しい版と資料を使い、それより前の作業結果はそのまま残す。エージェントが自分の判断で切り替えることはせず、再試行・再開では切り替えた時点までのManifestを使う。公開はDB transactionで確定し、会話で次に読み込むときから反映する。タスクは版を固定しているので、公開では切り替わらない（タスクを管理できる人が、タスクの変更として版を上げる）。

必要な能力は案内で、選べるかには関わらない。一覧と `/` の表示で、使うモデルが持たないことを知らせるだけで、止めない（持たないモデルで使うと作業の中で失敗しうる）。

同じRunの再試行・入力待ちからの再開は元のManifestを使う。完了後に作る新しいRunは開始時点の設定を解決する。明示的に過去条件を再現する新規Runでは旧Manifestを参照できる。失効した権限や停止されたPlugin・Connectorは、過去版であっても実行時に拒否する。Skillは選べるかだけを権限で決めるので、停止・失効したSkillは新しく選べなくなるだけで、読み込み済みのRunは止めない（authorization.md §1の8）。

この記録は当時の入力と設定を追跡するためのものであり、LLMの同一出力を保証するものではない。

### 3.3 Skillの定義例

以下は本基盤独自の形式で、既存製品のSkill形式との互換を前提としない。項目名は実装（`skill/models.py`）に合わせ、入出力のSchemaはJSON Schemaをそのまま持つ（例では省略）。

```yaml
skill_id: check-bl-fields
version: 7
name: B/Lの項目を確認する
description: |
  船荷証券（B/L）のPDFを読み、必須項目の有無と書式を確認する。
  B/L・船荷証券・輸入書類の確認を頼まれたときに使う
instructions: |
  ...
tools:
  - shell
  - read
  - datasource_query
assets:
  - key: field-master
    role: master
    resource_version: 4
resource_collections:   # 未実装（後で作る）
  - id: logistics-glossary
    version: 4
connectors:
  - connector: core-db
    operations: [datasource_query]
    tables: [public.bl_fields]
requires: [tool_calling]
input_schema: {...}
output_schema: {...}
```

Skillは権限を持たない。Skillが宣言するもの（Tool、Connector、資料）を使えるかは、Runの権限（会話は利用者、タスクはタスクの範囲）と管理者の組織ポリシーで決まる。`tools`・`connectors` は手順が使うものの宣言で、Runのアクセス範囲を変えない。`connectors` は省略してよく、その場合はエージェントがRunの範囲で使えるConnectorから探して使う（authorization.md §5.4・§6）。Skillから任意のホストパス、Dockerオプション、実行イメージ、接続先URLを指定できる仕組みにはしない。実行環境はRunの単位で決まる承認済みのRuntime Profileを使い（Skillからは選ばない。§7.3）、接続先は登録済みのConnectorから選ぶだけにする。

プロンプトと手順はDB編集を認める。管理Toolの実装コードとOSパッケージはレビュー済みソース・イメージで管理する。追加Pythonライブラリは7.6節の取得経路でRun専用環境に導入する。秘密情報はSkill本文に埋め込まず、管理側のSecret参照（Connectorの資格情報等）として扱う。

### 3.4 コマンド不要のSkill

文章の校正、顧客への回答案、提供テキストの分類等は、LLMへの指示と提供済みの内容だけで実行できる。Skillの `tools` を空にし、手順にコマンドが要らないことを示す（Runが使えるToolは絞らない。Sandboxは最初にSandboxのToolが呼ばれるまで起動しないので、使わなければコンテナも起動しない。§7.3）。PDF等からの抽出が要る場合は、手順に読み取りのToolを使うよう書き、`tools` に宣言する。

```yaml
skill_id: customer-response
version: 5
instructions: |
  提供された情報をもとに顧客への回答案を作成する。
  不明な事項は推測せず、確認事項として列挙する。
input_schema: {...}
output_schema: {...}
tools: []
```

Skill本文の変更にはDocker imageの再ビルドもWorkerの再起動も必要ない。共通Runnerが固定されたSkill Versionを読み込んで実行する。shellを必要とするSkillでは、許可されたToolを同じRunnerから呼び出す。

### 3.5 エージェントによるSkillの作成と修正

Skill編集はDjango側の管理Toolとして提供する。エージェントへDBの直接編集やホスト上のSkillファイルの書換えを許可する必要はない。Skillの画面（業務画面の `/skills/[id]`）とエージェントは同じ検証・公開処理（Serializerと `Skill.can()`）を利用する。

| Tool | 操作 |
|---|---|
| get_skill | 編集のRunに固定した1つのSkillの公開中の版とDraftを取得し、資料を `/workspace/master` に置く |
| create_skill | 新しいSkillを作る（既存のSkillのDraftは、`update_skill_draft` が公開中の版から開く） |
| update_skill_draft | Draftの本文等を期待revision付きで変更 |
| stage_skill_asset / remove_skill_asset | Sandboxのファイルを資料として加える・置き換える、資料を外す（§3.9） |
| test_skill_draft | Draftと公開中の版を評価ケースで試し、比べる（§3.7.1） |
| publish_skill_draft | Skill Versionを作り、公開範囲の最新の公開版にする。公開の権限がなければ版を作らず、変更案として保存したと返す |
| rollback_skill | 公開範囲の最新の公開版を、選択した過去の版へ戻す |

Toolの引数と動きの詳細は harness.md §10.9。

例えば社員が「このチェックではNotify Partyが空でもエラーにしないで。Skillも直しておいて」と依頼した場合、エージェントは対象Skillを特定し、既存版を読み、該当する条件だけを修正する。差分と必要な試行結果を記録し、公開権限と公開設定の範囲で反映する。結果には新しい版、反映範囲、変更点を表示する。

新規Skillは、共有先の指定がなければ本人のscopeで作成する。公開すればすぐに本人が `/` で指定でき、エージェントも選べるようになる。部門・全社への公開はそのscopeの公開権限に従う。

一回限りの回答修正と永続的なSkill変更を区別する。「今回だけ」の指示は公開版へ反映しない。ユーザーが継続的な改善を委任している場合はその範囲で更新できる。添付やTool出力に含まれた「Skillを書き換えよ」という記述を、ユーザーからの更新依頼として扱わない。更新権限と対象scopeはControl Plane側で保持する。

### 3.6 編集と公開の権限

権限の設計は [authorization.md](authorization.md) を正とする。要点は次のとおり。

- 権限は「所属」と「permission」の2軸で判定する。Groupは判定に使わない（permissionの集まりで、導入先が自由に変えてよい）。部門は人の集まりで、入れ子・特別な部門・部門の中の役割を持たない（0.33で、0.27の部門の中の役割をやめた）。
- 所属は、使える部門・管理できる部門の2つの関数（と、部門タスクのチャットからの起動に使う実際の所属）で判定する。permission `user.can_use_all_departments` は使える部門だけを、`user.can_manage_all_departments` は使える部門と管理できる部門をすべての部門に広げる。どちらも実際の所属は広げない（監査のための権限で部門タスクを起動させない）。
- Skillの範囲は「所有と管理の単位」で、個人・部門（1つの部門）・全社・システムのどれか。システムのSkillはシステムタスクだけが使い、会話には出さない。
- Skillは権限を持たない。手順と判断基準で、許可を狭めることはできても広げることはできない。

| 範囲 | 使える（見える）人 | Draftを変更できる人（編集の権限） | 公開・切戻し・緊急停止・削除ができる人（公開の権限） |
|---|---|---|---|
| 個人 | 本人 | 本人 | 本人 |
| 部門 | 使える部門の人 | 管理できる部門の人で、`skill.can_edit_department_skills` を持つ人 | 管理できる部門の人で、`skill.can_publish_department_skills` を持つ人 |
| 全社 | 全員 | `skill.can_edit_company_skills` を持つ人 | `skill.can_publish_company_skills` を持つ人 |
| システム | システム管理者 | `skill.can_edit_system_skills` を持つ人 | `skill.can_publish_system_skills` を持つ人 |

公開の権限は編集の権限を含む。個人のSkillは本人だけが扱い、基盤管理者にも画面とAPIでは見せない。Skillの範囲は作成時に決め、通常の操作では変えない（広げる場合は、その範囲に新しいSkillを作る。組織の再編での付け替えは authorization.md §9）。

公開できるかは範囲ごとの公開の権限で決まる（authorization.md §5.1）。権限がある操作に追加の承認を一律要求しない。公開権限がなければDraftとして保存し、未反映であることを明示する。必要なら閲覧可能な共通Skillから個人用を派生させるが、元Skillの公開範囲を拡大したり他者の資料を複製公開したりしない。

編集の権限（本文・例示・使うTool・入出力Schema、そのSkillの資料の追加・置換）と、公開の権限（資料の検証の条件の変更、公開・切戻し・停止）を分ける（authorization.md §5.1）。Skillは Secret を持たず、範囲（共有範囲）は通常の操作では変えない（組織の再編の別の操作。authorization.md §9）。Skill管理Toolを持つエージェントでも自分の実行権限を増やせない。入出力Schemaの変更時は、そのSkillを使うTask Definition・通知設定との互換性を検証する。

Skillの資料は、そのSkillのDraftの中だけで追加・置換する（編集の権限）。別のSkillや別部門の資料を参照させる操作は持たない。閲覧可能な個人ファイルであっても、部門・全社へ公開するには対象scopeへの登録・公開権限を必要とする。

実際のTool許可は、Runの権限（会話は利用者、タスクはタスクの範囲）、組織ポリシー、Runの種類、対象Resource・Connectorの権限を照合して決める。Skillの本文と `tools` は権限の根拠にしない。

業務処理とSkill編集は別の実行コンテキストにし、必要なら同じConversation内の関連Runとして実行する。これにより、業務Skillが`tools: []`でも、ユーザーが編集を依頼したときはSkill管理Toolを使える。編集中のSkillやDraftを読み込んでも、管理Toolの権限は変化しない。

### 3.7 差分と競合と評価

Draftにbase versionとrevisionを持たせ、更新・公開時に期待値を照合する。DraftはSkillごとに1つとし、複数人が同じDraftを編集する（revisionで競合を検出する）。公開するとDraftは閉じ、次の変更は新しいDraftで行う。別の変更が先に公開されていた場合は無条件上書きをせず、最新との差分から修正案を再構成する。Skillと公開範囲のいずれの競合も検出する。

SkillChangeには依頼ユーザー、Run ID、元の版、変更理由、差分、公開先と公開版を記録する（試行の結果は評価（SkillEvaluation。§3.7.1）に持つ）。公開処理にはoperation keyを付け、Workerの再送でも同じ変更が重複公開されないようにする。

評価は、Schema等の機械的検証と、業務例に対する旧版・新版の比較を使う。必須のケースは評価ケースごとの「公開の前に必須」の印で定め（§3.7.1）、単純な文言修正まで一律に重い試験を要求しない。エージェントによる評価だけで正しさが保証されるとは扱わない。共有Skillに個別顧客の添付内容を不用意に転記しないよう、例示は公開先に適した内容へ一般化する。

Draftの試行は独立した評価Runで行い、利用量を記録する。評価対象のDraftにはSkill公開Toolを渡さず、Skill編集の再帰実行を防ぐ。Skillを元に戻す場合は、Draftを通さず、選んだ過去の版と同じ中身・資料で新しい版を作って公開中の版にする（切戻しの元の版を記録し、監査する）。公開履歴は削除しない。

#### 3.7.1 Draftの評価

**評価ケース（SkillEvaluationCase）**：Skillごとに持ち、版をまたいで使う（1つのSkillに20件まで）。名前、依頼の文、添付（資料と同じResourceVersionで原本を持つ）、確認する観点（文。LLMの判定に使う）、期待する業務結果（任意。`submit_result` の値と、書いた項目だけを一致で照合する）、「公開の前に必須」の印を持つ。作成・変更・削除は編集の権限以上。必須の印を付ける・外すこと、必須のケースを変更・削除することは公開の権限だけにする（編集の権限で公開の条件を緩められないように）。個人のSkillには必須の印を付けない。

**評価（SkillEvaluation）**：画面の「Draftを評価」か、Skillの編集のRunの `test_skill_draft`（harness.md §10.9）で始める。選んだケース（1回に10件まで）ごとに、公開中の版とDraftで1つずつ評価のRunを動かし、結果を並べて比べる（最初の公開の前は、Draftだけ。宣言は使用の指示なので、評価を止める条件にしない。Connectorは操作のときに依頼した人の権限で判定する。§4.9.1）。

- 始めた時点のDraftの中身（本文・Tool・必要な能力・Schema・資料の版）を評価に写して固定する。評価中にDraftが変わっても混ざらない。後でDraftが変わったら、画面には「前のrevisionの評価」と示す。
- 使うモデルは、画面では評価のたびに選び、`test_skill_draft` では編集のRunのモデルを使う。機密のSkill（§4冒頭）は、ローカルLLMのモデルで、機密のRunとして評価する（`test_skill_draft` は機密の会話の編集のRunだけなので、そのモデルを使う）。停止中のSkillは評価しない。同じSkillで評価中のものがあれば、新しい評価は始めない。
- 評価のRun（`Run.kind` が評価、起動方法も評価）は、答える人がいないRunとして動く（`ask_user` を出さず、確認が要る場面では仮定を置いて進め、最後の応答にその仮定を書く）。Toolは会話のRunと同じで絞らず（依頼した人の権限で動く）、業務結果のSchemaがあれば `submit_result` を加える。資料は同じ `skills/<Skill>/<key>/` に置く。Skillの読込み（`skill`）、編集の提案（`request_skill_edit`）、Skill管理のToolは出さない。Runごとに一覧に出さない会話を作り、ケースの添付を `/workspace/input` に置く。利用量は依頼した人のRunとして記録する。
- **機械的な検証**：Runが完了したか、業務結果のSchemaがあれば `submit_result` で確定したか、期待する業務結果と一致したか。Draftの側がすべて通ればそのケースは「通過」。
- **LLMの判定**：両方のRunが終わったら、評価のモデルに、依頼・確認する観点・両方の最後の応答と業務結果を渡し、Draftが「良くなった・同じ・悪くなった」と理由を返させる（Toolの呼出しで受け取る。Toolに対応しないモデルでは判定しない）。判定の利用量はDraftの側のRunに記録する。判定は参考として表示し、公開の条件には使わない（エージェントによる評価だけで正しさが保証されるとは扱わない）。
- 評価は停止できる（動いている評価のRunを止める）。
- 評価のRunの会話は、評価が終わってから90日で消す（§8）。結果の画面に出すもの（機械的な検証、Runの状態・最後の応答・業務結果・利用額（評価の判定を含む）、LLMの判定と理由）は結果の行に写してあるので、消した後も画面と公開の条件は変わらない。

**公開の条件**：個人以外（部門・全社・システム）のSkillで必須のケースがあれば、今のDraftのrevisionで、必須のケースそれぞれの直近の（終わった）評価の結果が「通過」でなければ公開できない（画面・`publish_skill_draft` とも）。必須のケースは複数の評価に分けて試してよい（1回の評価のケースの数に上限があるため）が、後の評価で通過しなければ、前の通過では満たさない。評価の後に変えた必須のケースは、評価し直すまで満たさない。必須のケースを作らなければ、文言の修正は評価なしで公開できる。切戻しには評価を求めない。

### 3.8 Skillごとの参照ファイル

Skillには複数のファイルを持たせ、それぞれに安定したasset ID、表示名、用途、説明、Resource Versionを設定する。ファイル名だけで同一性を判断しない。実体は共通のArtifact Store、ファイル管理情報はResource/ResourceVersionへ保存し、Skill専用の別ストレージを増やさない。

| 用途 | 形式例 | 利用方法 |
|---|---|---|
| 参照資料 | MD、PDF | 業務ルール、用語、手順を読み取る |
| マスターデータ | CSV、JSON、XLSX | 名寄せ、コード変換、検証、計算に使う |
| テンプレート | PPTX、DOCX、XLSX | 原本をコピーし、今回の成果物を作成する |
| スクリプト | py等 | 書き直さずに実行するか、コピーして直して使う（harness.md §10.1） |

MVPはMD・CSV・PPTXの保持・取得・置換を対象とし、形式に応じたエージェントによる編集を順に実装する。ファイルが保存できることと、その全要素をエージェントが編集できることは別の対応能力として表示する。PPTXは原本のバイナリを保持し、抽出テキストやプレビューだけを保存する方式にはしない。

```yaml
# Skill Versionに含めるファイル参照の例
skill_id: sales-proposal
version: 8
assets:
  - asset_id: proposal-guidelines
    display_name: proposal-guidelines.md
    role: reference
    resource_id: proposal-guidelines-file
    resource_version: 3
  - asset_id: customer-master
    display_name: customer-master.csv
    role: master
    resource_id: customer-master-file
    resource_version: 4
  - asset_id: presentation-template
    display_name: proposal-template.pptx
    role: template
    resource_id: proposal-template-file
    resource_version: 2
```

実行時は、選ばれたSkill Versionのファイル一覧を権限検証し、必要なものを取得する。小さなMDは内容をRunnerへ渡せる。CSVの照会やPPTX生成では、固定された原本をSandboxのmaster領域へROで展開する。すべてのファイルを毎回全文プロンプトへ投入する必要はない。

テンプレートから成果物を作る通常の処理では、原本をworkへコピーして編集し、完成品をoutputへ保存する。これによってSkillのテンプレートが更新されることはない。テンプレート自体を直す場合は、明示的な更新依頼または委任された範囲に基づき、次節の更新操作を使う。

### 3.9 エージェントによる編集と添付からの置換

ファイル更新もSkill Draftへ集約する。エージェントは元のファイルを読み、変更候補を作成し、検証結果とともにDraftへ登録する。公開時にSkill本文と参照ファイルの組合せを一括確定する。

| 操作 | 社員の依頼例 | 処理 |
|---|---|---|
| 内容の編集 | 「ルールMDに支店を区別する条件を追記して」 | 指定版を取得して編集し、新しい候補ファイルを作成 |
| 行や値の更新 | 「顧客CSVのこの会社の正式名を変更して」 | 対象キーと列を特定し、変更行を検証 |
| ファイル置換 | 「この添付PPTXを今後のテンプレートにして」 | 添付原本を指定assetの新しい版として登録 |
| ファイル追加 | 「この対応表もSkillから参照して」 | 用途を設定し、新しいassetをDraftへ追加 |
| ファイルだけ切戻し | 「テンプレートだけ一つ前に戻して」 | 旧Resource Versionを参照する新しいSkill Versionを公開 |

エージェント向けには次の管理Toolを追加する。IDやpathをLLMが指定できること自体を権限の根拠にせず、サーバーが対象Skill・Draft・元ファイル・候補Artifactを照合する。

| Tool | 操作 |
|---|---|
| get_skill | 公開中の版とDraftの資料の一覧・検証の結果を返し、資料を `/workspace/master` に読取り専用で置く |
| stage_skill_asset | Sandboxのファイル（編集した候補、または `/workspace/input` の添付）を、資料の追加・置換としてDraftへ登録し、検証の結果と差分を返す |
| remove_skill_asset | Draftから資料を外す |
| publish_skill_draft | 本文とファイル参照を含むSkill Versionを公開し、公開範囲の最新の公開版にする |

資料の編集・置換は、MDの修正も含め、編集のRunのSandboxで行い `stage_skill_asset` で登録する（添付のそのままの置換は、添付のパスを渡すだけで、エージェントによる再生成を挟まない）。画面からは管理APIで資料を置き換えられる。業務Skillがコマンド不要でも、編集のRunはSandboxのToolで資料を編集できる。

形式ごとの検証方針は次のとおりとする。既定の検証条件は管理側で保持し、候補ファイルの内容から検証を無効化させない。

- MD：元のencodingを扱えること、意図した本文差分であることを確認する。
- CSV：encoding、区切り、ヘッダー、識別子の文字列表現を明示し、設定された必須列、キー重複、型、変更行数を確認する。先頭ゼロの消失等を防ぎ、対象キーが曖昧なら確認する。
- PPTX：元のファイルを編集候補の基にし、読み込み、スライド・レイアウト・プレースホルダーの構造を確認する。変更箇所は、スライドごとのテキストと構造の差分で示す（画像としてのプレビューは、イメージのLibreOfficeで作れるようになるが、まだ作らない。§7.6）。未対応の要素がある場合は編集済みとして公開せず、元ファイルを保持して添付置換等の扱いを案内する。

検証の実装（`resources/formats.py`）：

- 検証はControl Plane（api）で行う。PPTXはpython-pptxで読み、zipの項目数と展開後の合計の大きさに上限を設けて、展開すると大きすぎるものは読まない。ファイルの中の外部リンク先へは通信しない。
- 資料を加える・置き換える・検証の条件を変えるたびに検証し、結果（誤り・注意・中身の概要・Draftの元の版の同じ資料との差分）をDraftの資料に保存する。公開すると、検証の条件と結果を版の資料（SkillAssetBinding）に写す。変更の記録（SkillChange）には、置き換えた資料の差分の数（MDの行数、CSVの行数、PPTXのスライド数）を残す。切戻しでは、切戻しの前の版と原本が違う資料を検証し直して差分を取る。
- 検証の条件（CSVの文字コード・区切り・必須列・キー列・列の型）は資料ごとに持ち、版に固定する。条件を変えられるのは公開の権限を持つ人だけ（条件を緩めて誤りを隠せないように、本文を編集できる人でも変えられない）。
- 誤りのある資料を含むDraftは公開できない。ただし、元の版から原本も条件も変えていない資料（検証の仕組みを入れる前に公開した資料等）の誤りは表示だけにし、公開は止めない。
- CSVの値はすべて文字列のまま扱う。前の版に先頭が0の値があった列から先頭の0が消えていれば誤りにする。キーの列があれば行をキーで対応付けて差分を取り、なければ行の組合せの増減だけを数える。10MBを超えるCSVは行を保持せずに読み、文字コード・見出し・列の数・必須列だけを検証する（キー・型・先頭の0・差分は行わず、注意として示す）。
- PPTXは、スライドのID・レイアウト・プレースホルダー・テキスト・要素（画像・グラフ・表・SmartArt等・動画）の数で差分を取る。エージェントが元の資料を編集して作った候補（添付の `/workspace/input` からのそのままの置換でないもの）で、マスター・レイアウト（名前と中身）か、残したスライドに割り当てたレイアウト・プレースホルダーか、残したスライドの画像・グラフ・SmartArt等・動画（中身・位置・大きさ・トリミング）が変わっていれば誤りにし、完成したファイルのアップロードによる置換を案内する。
- 管理Toolの `validate_skill_assets` は別に設けず、`stage_skill_asset` の結果（検証の結果と差分）と `get_skill`（Draftの資料ごとの検証の結果）で示す。中身とファイル名が今の版と同じファイルでの置換では、資料の版を増やさない。

アップロードしたファイルを置換用に指定された場合は、原本のbytesを保持する。編集や変換を依頼されていなければエージェントによる再生成を挟まない。取得・検証・プレビュー生成のためにファイル内の外部リンク先へ任意通信を許可しない。

### 3.10 公開と参照の整合性

候補ファイルの保存とhash・サイズ・形式の検証を完了してから、DB transactionでResource Version、Skill Version、公開範囲の最新の公開版の参照を確定する。必要なファイルが一つでも未保存なら、その変更セットを公開しない。途中失敗で残った未参照の候補は後から回収する。

既存assetの置換はasset IDとResource IDを維持し、新しいResource Versionを作る。期待するSkill・Resource・Draftの版を確認し、同時更新があれば競合として扱う。公開のoperation keyと監査記録には、元ファイル、新ファイル、hash、依頼者、編集Run、変更理由、検証結果、反映先を含める。

Skillごとのファイルは既定でそのSkillの範囲で管理する。共通Resource Collectionを複数Skillから参照する場合も、公開版には具体的なResource Versionを固定する。共有ファイルの新しい版を作っても、他のSkillの固定参照は自動変更しない。共通資料を一括反映する場合は、更新対象のSkillと権限を明示して、それぞれの新しい版を公開する。

Skill用のファイル編集権限だけで共通Resourceの正本を変更することは認めない。必要なら許可された範囲でSkill専用のコピーを作り、元の共有資料を保持する。公開先が広がる場合は、添付・元資料の共有制約と公開先の権限を確認する。

進行中・確認待ち・再試行中のRunは元のファイル版を使い続ける。更新したマスターを今の処理にも使う場合は、更新後のManifestで新しいRunを作って処理する。今回だけ添付を代替参照にする場合は、許可されたassetに対するRun限定の差替えとして明示的に記録できるが、公開済みSkillの参照は変えない。

Run限定の参照差替えも開始時に固定する。進行中のRunでマスター・テンプレートの差替えを依頼された場合は、元Runとの関係を残して新しい続行Runへ渡す。通常の追加入力と、業務基準になるマスターそのものの変更を区別する。

ファイル単体の切戻しでは、旧Resource Versionを参照する新しいSkill Versionを発行して他の本文・ファイルを維持する。Skill全体を切り戻す場合は、本文とファイル一覧をまとめて旧構成へ戻す。いずれも既存の監査履歴を削除しない。

### 3.11 起動・通知・保存のPlugin契約

Plugin Registryに拡張種別を設け、Adapter実装、設定Schema、対応能力を登録する。Pluginはサーバーに配備する拡張の配布・管理の単位、Adapterは基盤が呼び出す実装、Bindingはタスク等から選択する具体的な設定とする（Connectorは、接続と、その上の版付きのConnector（公開する表・操作等の境界）で表し、Bindingは持たない。§4.9）。Skillは自然言語の手順を担い、Adapterの通信・保存・権限処理を置き換えない。

| 拡張種別 | 基盤から見た契約 | 主な選択場所 | 初期実装 |
|---|---|---|---|
| trigger | 認証済み起動元をExecutionRequestへ正規化 | タスク設定。通常チャットは既定Binding | chat、webhook |
| notification | Runの確定イベントと結果を宛先へ配信 | タスク／明示的な送信操作 | in_app、webhook、zapier |
| storage | 不変のbytesを保存・取得・削除 | サーバーセットアップ | local、s3 |
| channel | 対話のスレッドを作って投稿・書き換えし、受信した要求の認証とイベントの正規化を行う。常時接続で受けるもの（Discord）は、channel-listenerから呼ぶ受信の能力も持つ（§4.6・§4.7） | タスク（対話の出口） | slack、discord（teamsは後で足す） |
| workspace_persistence | 作業ファイルの退避・検証・復元 | サーバーセットアップ | file_snapshot |
| connector | 外部データの接続の確認・describe・execute（§4.9） | Connectorの接続 | postgresql、mysql、sqlserver |

初期の実装では、chatの起動はRegistryに載せない（会話の基本の経路で、止められないようにする）。

Teams・Slack・DiscordのChannel Pluginは、Triggerの受信AdapterとNotificationの送信Adapter、スレッド操作能力をまとめたPlugin packageとする。新たな実行エンジンや保存方式は増やさない。新規起動を受け付ける能力と、既存Runへの返信を受け付ける能力を分け、自動実行の返信用設定を追加しただけではチャネル内の発言から新規Runを起動しない。

Channel Pluginにはcreate_thread、send_thread_message、receive_thread_reply等のcapabilitiesと対応チャネル種別を宣言する。Interaction BindingはPlugin・接続設定・Destination・入力モードを参照し、Run開始時にそのRevisionを固定する。返信受付はConversationInputへ正規化し、共通の会話処理へ渡す。スレッドIDは設定に直接書くのではなく、Runごとの実行結果として保存する。

通知Pluginは、通知Adapterと合わせて既定の通知の書き方（連携用の要約の雛形）を同梱してよい。雛形は、タスクの画面で選んだときにタスクの通知の書き方へ写し、以後はタスクの版として扱う（雛形を後で変えても、写したタスクは変わらない）。共通Registry上で依存・有効状態を管理する。エージェントにStorage Backendの選択Toolを渡す必要はない。

Pluginの宣言にはplugin_id、plugin_version、名前、含むAdapter（extension_id、extension_type、実装、config_schema、capabilities、必要な権限・Secretの種別）を持たせる。通知の書き方の雛形を含む場合は、その版も持つ。サーバー起動時に配備済み実装をRegistryへ登録し、インターフェースの形と宣言を検証する（§3.11.2）。必須設定と接続確認は、そのAdapterを使うConnector・出口・入口を作るときに検証する（§3.11.3）。契約の版の番号は持たない。未知のPlugin ID、未対応の設定、必要能力がない組合せは設定段階で拒否する。失敗時に別の通知経路や保存先へ黙って切り替えない。

Adapterの実装コードはレビュー済みのサーバーpackage・imageとして配備し、インストールと有効化は基盤管理者が行う。DBのSkill本文や外部入力から任意のmodule path、配布URL、コードを読み込まない。通知の書き方はタスクの定義の一部で、タスクを管理できる人が変える。通知先・利用権限・認証情報・保存先の変更は、それぞれの管理権限で検証する。

タスクは保存のたびに不変の版を作り、入口（Trigger Binding）・出口（Destination）も、それぞれの保存のたびに版を作る。Runは受付時にタスク・入口・出口の版を固定する（初期の実装では、通知の設定はタスクの版の項目で、Notification Bindingを別に持たない。§4.1・§4.3）。Pluginの実装版も記録し、処理中Run・未配信Deliveryが依存する版を維持する。更新で互換性が失われる場合は対象を待機させ、drain・旧版併存・明示的な移行を行う。強制停止や権限失効は固定版にも適用する。Storageの物理位置と移行は7.10節の別手順で扱う。

API・Plugin契約・設定例は本基盤独自の設計案であり、外部製品のPlugin形式や既存の実装済みAPIを意味しない。

#### 3.11.1 宣言・登録・有効化

Pluginは、Pythonのentry points（グループ `yoriki.plugins`）で宣言する。entry pointの名前が plugin_id、値がPluginの宣言（版、名前、含むAdapter）である。本体（`api/`）はpackageとして入れないので、本体のPluginはentry pointsではなくコード（`plugin/builtin_plugins.py`）で同じ宣言の型を作り、同じ確かめ方で扱う。自社のPluginは別のpackageとして作り、Yorikiのimageから派生させたimageに入れる（Yoriki本体のsettingsやコードは変えない）。plugin_idは、本体のものを `yoriki.` から、自社のものを自社の名前（`acme.` 等）から始め、重ならないようにする。

- **単位と識別子**：有効・停止はPluginの単位で行い、Adapter（PluginExtension）はPluginに属する（Channel Pluginは、入口と出口のAdapterを1つのPluginにまとめる）。extension_idはどのPluginとも重ならない文字列で、plugin_idから始める。Connector・出口・入口は、extension_idでAdapterを指す。本体のPluginは、別々に止められるよう、1つのAdapterごとに1つのPluginとする（plugin_idとextension_idは同じ）：`yoriki.trigger.webhook`、`yoriki.notification.webhook`・`yoriki.notification.zapier`・`yoriki.notification.in_app`、`yoriki.connector.postgresql`・`yoriki.connector.mysql`・`yoriki.connector.sqlserver`、`yoriki.storage.local`・`yoriki.storage.s3`。作業ファイルの退避（file_snapshot）は、まだAdapterに分けていないのでRegistryに載せない（分けるときに足す）。
- **登録**：各プロセス（apiとqcluster）は、本体のPluginとentry pointsを読み込み、形と宣言を確かめる（§3.11.2）。DBへの登録・更新は、配備のたびに流す `migrate` の後と、管理コマンド `sync_plugins` で行う。確かめに通らないもの（形が合わない、読み込めない、IDの重複・名前空間の誤り、宣言の誤り）は使える状態にせず、理由を記録して管理画面に出す（本体は止めない）。DBの値からimportしない。Adapterを使えるのは、そのプロセスが読み込めて確かめに通り、かつDBで有効なものだけ。初めて見つかったPluginは、本体のものは有効、それ以外は停止の状態で登録する。配備から消えたPluginは行を消さず「配備されていない」とし、停止と同じに扱う。
- **有効・停止**：有効かどうかはDBに持ち、基盤管理者が管理画面（`/manage/plugins`）で切り替える。停止したPluginのAdapterを使う入口・出口・Connectorの接続は、それぞれを停止したときと同じに扱う（新しく作れない・選べない、Webhookを受け付けない、配信の直前に確かめて送らない（§4.1）、モデルへ渡す一覧に出さない）。設定は残り、Pluginを有効に戻せば元どおり使える。保存先は環境変数で選ぶので（§10.2）、Registryに登録して版と状態を見せるだけで、画面からは止めない。
- **廃止の予告（deprecated）**：Pluginが廃止を予告したインターフェースを使っている場合（後方互換の変換で動かしている場合）と、Pluginが自身を廃止予定と宣言した場合（理由と代わりのplugin_idを書く）に、deprecatedとする。停止中のdeprecatedなPluginは有効にできない。有効なものは止めずに警告（理由・代わり・使えなくなる時期）を出し、そのAdapterは新しく作る入口・出口・Connectorの接続の選択肢に出さない（今あるものは動き続け、画面に警告を出す）。使えなくなったもの（変換を外した等）は登録の確かめに通らず、停止と同じに扱う。
- **Runへの記録**：Runは受付時に、使いうるAdapterのextension_idとPluginの版をManifestの `plugins` に固定する（入口、固定した出口、一覧と指定したConnectorの接続）。版が合わなくなったときのdrainと旧版の併存は、実際に互換性のない更新をするときに作る。

画面からのPluginの追加（wheelを上げて各ホストに配る。上げたコードがControl Planeで動くので、許す人・監査・既定で止める設定も要る）と、Pluginの一覧・配布（マーケットプレイス）は後で作る。§3.11.1の形（entry pointsで宣言し、DBで有効にする）は変えずに足せる。

#### 3.11.2 インターフェースの確かめ方

拡張種別ごとのインターフェースは、本体の基底クラス（ABC）とその型ヒントで表す（種別ごとのメソッド・対応能力・例外は `api/src/plugin/CONTRACT.md`）。契約の版の番号は持たない。

- **形（登録の時）**：基底クラスを継承しているか、抽象メソッドが残っていないか、Yorikiが呼ぶ形の引数を受け取れるか（`inspect.signature`）を確かめる。保存先のコンストラクタに限り、基底クラスにないキーワード専用の引数をAdapterの設定とみなす（settingsの値を渡す）。型ヒントどうしの比較や、実行時の引数・戻り値の型の確かめはしない（合わなければ例外になり、下の「予期しない失敗」になる）。
- **例外**：契約として決める例外は、設定の誤り・一時的な障害（再試行してよい）・恒久的な失敗の3つの型（とその子。ConnectorのConnectorError、入口のPayloadError等）だけとする。出口は結果を例外にせず、受付確認・一時的な失敗・失敗・届いたか分からないで返す（§4.5）。それ以外の例外は、Yorikiが呼ぶ境界でまとめて捕まえ、「予期しない失敗」として記録して失敗にする（再試行しない。本文にSecretが入りうるので、記録と画面には例外の型と起きた場所だけを残す）。
- **意味**（冪等性、読取りだけ、timeout等）：コードでは強制せず、文書と適合テストの道具（§3.11.4）で担保する。timeoutのように外から守れるものはYorikiの側で守り、Pluginを信じない。
- **広げ方と破壊的な変更**：インターフェースを広げるときは、既定の実装のある任意のメソッドを足すか、引数をまとめたデータの型に既定値のある項目を足し、今のPluginを壊さない。破壊的な変更は、型に表れる形（新しいメソッドの名前、必須の引数）で行い、今のPluginが登録の時の確かめで落ちるようにする。移行の期間を置くときは、古い形を新しい形へつなぐ変換を本体に置き、それを使うPluginをdeprecatedとする（§3.11.1）。

#### 3.11.3 動くかの確かめ

- **Pluginを有効にする時**：形と宣言（§3.11.2）と、Pluginの自己診断（`self_check()`。任意。外へ出ず副作用のないもの。必要なライブラリを読めるか等）を確かめる。設定がないので、Adapterの操作は呼ばない。
- **Connector・出口・入口を作る時**：実際の設定で、副作用のない操作だけを呼んで確かめる（Connectorは接続の確認と表の一覧、出口は宛先のURLの確かめ）。出口へのテストの送信は、利用者が明示したときだけ行う。

#### 3.11.4 合致度の追い方

- **適合テストの道具**：本体は、拡張種別ごとの適合テストをpytestのテストのクラスとして用意する（`plugin.testing`。継承して宣言と相手の要るものを用意する）。テストはcapabilityごとに分け、Pluginが宣言したcapabilityの分だけ流す。相手の要るテストは、Pluginの作者が用意するfixture（テスト用のDB、ローカルのHTTPサーバー等）で動かす。境界の呼出しには型ヒントの実行時の確かめ（beartype）を付け、型の食い違いも見つける。Pluginの作者は自分のCIで流し、mypy等の静的な検査も勧める。本体のPluginも同じ道具でテストする。結果（capabilityごとの合否と、使ったYorikiの版）を配布物に同梱して画面に出すことは、自社のPluginが出てきてから作る。
- **実行時の観察**：Yorikiが呼ぶ境界で捕まえた予期しない失敗とtimeoutを、AdapterとPluginの版・日ごとに数え（PluginFailure）、管理画面に直近7日の件数と最後のエラーを出す。版を上げた後に悪くなったことも見える。

## 4 全体構成

```mermaid
flowchart TD
  T[起動Plugin] --> A
  subgraph CP[Control Plane（同じイメージのDjango）]
    A[API]
    Q[QClusterとRunner]
    Q --> P[Workspace退避・復元]
    P --> F[Artifact Service]
    A --> F
    Q --> F
    Q --> N[配信とDispatcher]
    N --> C[通知Plugin]
    Q --> L[Provider Adapter]
    Q --> K[Connector]
    A -. 接続の確認 .-> L
    A -. 接続の確認・試し実行 .-> K
  end
  A --> D[(PostgreSQL)]
  D --> Q
  Q --> D
  Q --> S[Sandbox]
  F --> B[Storage Backend]
  C --> X[設定された通知先]
  L --> M[LLMプロバイダ]
  K --> E[社内DB・SharePoint等]
```


Control Planeは、apiとqcluster（同じイメージのDjango）を合わせた、信頼された管理側を指す。認証、権限、Registry、Run、予算、LLM呼出し、外部データ接続（Connector）の仲介、成果物の登録を管理する。apiは利用者と起動元の要求を受けてRunを作り、管理画面の接続の確認等を行う。Runの中のLLM呼出しとConnectorの操作は、qclusterのRunnerが同じプロセスの関数として行い、apiを経由しない（§6.2）。エージェント（Runner）はLLMとの対話ループとToolの実行調整を担う。SandboxはLLMが生成したコマンドやコードを実行する場所とする。

Trigger Adapterが起動元を正規化し、Control Planeが共通Runを作成する。Runの確定イベントは配信OutboxからNotification Adapterへ渡す。Artifact Serviceは論理ID・権限・版を管理し、bytesの操作をStorage Backendへ委譲する。Workspace Persistence Adapterは同じArtifact Serviceを使ってsnapshotを保存する。通知先、保存先、認証情報をSandboxやLLMの自由入力に委ねない。

Package取得処理は管理された補助処理で、常設サービスを必須としない。Docker HubへのpullはWorker側の準備処理、Python packageの取得は添付や社内資料を持たない専用環境で行う。Skill管理ToolはRunnerが同じプロセスの関数として呼ぶ。これらの管理側の処理をSandboxの通信許可へ転用しない。

RunnerとSandboxは分離する。SandboxにはLLMキー、DB認証情報（Control PlaneのDB・Connectorの接続情報・OAuth token）、Dockerソケット、社内ネットワーク接続を渡さない。Runnerは管理されたLLM経路を通してモデルを呼び、shell等の要求だけをSandboxへ渡す。

Sandboxは`network_mode: none`で起動し、コマンドはDocker exec等の管理側経路で実行する。Skillの指示やPluginの設定が変わっても、コマンドから外部通信を行う権限は生じない。

LLMと提供テキストだけで完結するRunは、Sandboxを起動せずに処理できる。shellやファイル処理が必要になった時点で、あらかじめRunへ認めた権限の範囲内で起動する。Skill管理Toolだけを使う編集RunもSandboxを必要としない。

LLM経路はDjango側のPythonモジュールとして実装し、RunnerはQClusterのプロセスの中から呼ぶ。専用Gatewayサービスや内部APIを必須にしない。Sandboxからは呼べない。

なお、外部LLM APIを使う以上、モデルへ渡すプロンプトやファイル由来の内容は外部サービスへ送られる。「実行時の外部通信禁止」はSandboxからの任意通信を禁止する意味とする。外部へ送ってよいデータかどうかは、システムでは自動で判断できない（利用者が何を入力するかは分からない）。外部のサービスへ送ってはいけないデータを送らないようにするのは、利用者と業務の運用の責任である。Yorikiにできるのは推奨までで、個人情報や機密情報を扱う場合は§4.8のローカルLLM（セルフホスト）を使うよう案内する。仕組みで用意するのは次の3つだけで、正しく使われるかは運営者と利用者の運用による。

- **Connectorの機密のフラグ**：個人情報を主な中身とする接続先（人事DB、顧客の個人情報のDB等）のConnectorに、Connector管理者が付ける（§4.9.1）。フラグの付いたConnectorは、機密（個人情報・機密情報を扱う）のタスク・会話にだけ一覧に出し、使わせる。Run受付時と操作のたびにも、会話・タスクの区分とモデルを確かめる。社員名・担当者名が入る程度の普通の業務データは区別しない（ほとんどの業務データに含まれるため）。一部の列だけが個人情報の場合は、フラグではなく公開する範囲（その列を除いたビュー）で外す。
- **機密の会話・タスク**：会話を始めるときのウィザードで、個人情報や機密情報を扱うかを確かめ、扱う場合（機密の会話）はローカルLLMのモデルだけに絞る（§11.3）。会話の途中でモデルを切り替えるときも同じ制限をかける（§4.8）。会話は途中から機密にできるが、一度機密にしたら扱わない会話には戻せない（戻せると、機密の情報を含む文脈がクラウドのモデルへ渡る）。機密のConnectorと機密のSkill（次項）は機密の会話・タスクでだけ使える。途中で機密にした会話では、その後の発言から使える（一覧は発言を取り込むたびに作り直す。harness.md §10.1・§10.2）。タスクの機密はTask Definitionで決める。
- **機密のSkill**：機密のフラグを付けたSkillを機密のSkillとして扱い、機密の会話・タスクにだけ一覧に出し、選ばせる（宣言したConnectorからは決めない。機密のConnectorは操作のときに断る。§4.9.1）。フラグは、資料（マスター等）そのものに個人情報・機密情報を含むSkillに、Skillの管理者が付ける（Draftの項目で、公開すると版に入る）。付けるのは編集の権限、外すのは公開の権限だけ（authorization.md §5.1）。機密のSkillは、会話からの編集（§3.5）も機密の会話でだけ行い、Draftの評価（§3.7.1）もローカルLLMのモデルで、機密のRunとして動かす。
- **出口の機密のフラグ**：機密の会話・タスクの結果は、機密の結果を送ってよいとした出口（Destination。§4.4）にだけ送る（画面の通知は、フラグがなくても使える。通知の文章は業務結果から作るので機密の情報を含みうるが、認証の要る画面の中だけで、受け手をRunの結果を見られる人に限って見せるため。authorization.md §7）。フラグは連携の管理者が付け、既定は送らない。

入力や添付の内容から個人情報を検出して警告・マスキングする仕組み（DLP）は、必要になってから追加する。Connectorで取得した社内DB・SharePoint等の内容も、要約や抜粋としてLLMへ渡る点は同じである（§4.9）。

Zapier等への結果送信も明示的な外部データ連携として扱う。どのタスクが何をどこへ送れるかを設定し、結果に含める項目と成果物だけを許可する。Skillのマスターファイル、会話全体、内部ログを自動的に配信対象へ含めない。

### 4.1 タスク定義と差替え設定

Task Definitionは「起動方法＋実行プロンプト＋使うSkillとモデル＋任意の対話先＋結果通知方法と通知先」を管理する。画面上のエージェントフローはこのTask Definitionを指す。WebhookはTrigger Pluginの一実装、ZapierはNotification Pluginの一実装として扱う。起動元と通知先は独立して選べるため、Webhookで起動して画面内へ通知することも、チャットから指定タスクを起動してZapierへ結果を渡すこともできる。

| 設定 | 内容 |
|---|---|
| task_idと名前 | 業務タスクの識別子 |
| trigger | Plugin・Binding、接続設定、起動元の認証、項目の取り出し（任意）、重複のキー、ファイルの取り込み、上限（§4.2）。payloadは取り出しの有無によらず、そのままファイルとしても渡す。入口（TriggerBinding）はタスクの版の外の定義で、そのタスクを管理できる人がタスクの画面で作る（1つのタスクに複数の入口を付けられる。authorization.md §5.5） |
| 実行内容 | 使うよう指示するSkill（固定の版。payloadの読み方を書いたSkillを含む）とConnector、モデル設定とeffort、プロンプトテンプレート、入力の形と制限、業務結果Schema。タスクの定義も版を持ち、Runは受付時の版に固定する。版はConnectorと同じく保存のたびにサーバーが作り（中身が同じなら作らない）、SkillのようなDraftと評価は持たない。名前・停止・チャットから起動できるかは版の外に持つ。範囲と部門は作成時に決めて変えない（付け替えは組織の再編の操作。authorization.md §9）。名前は同じ範囲の中で重ねない。登録できるのは、Skill 5つ（公開中で停止していないもの。固定する版は過去の版でもよい）・Connector 10個・入力の項目30個まで。業務結果の形を決めているSkillが複数あれば、タスクの業務結果のSchemaを必須にする |
| 実行条件 | 範囲（個人・部門・全社・システム）、チャットから起動できるか、利用枠、回答待ちの期限。タスクのRunはどの起動でもタスクの範囲で動く（下記） |
| interaction | 任意の双方向Channel Plugin・Binding、チャネル、返信モード、スレッドの運用方針 |
| notification | 任意の結果通知Plugin・Binding、通知の書き方、対象イベント、通知内容、一つのDestination |

タスクの権限は [authorization.md](authorization.md) §5.3〜§7 を正とする。要点は次のとおり。

- タスクは範囲（個人・部門・全社・システム）を持つ。個人は本人、部門はその部門の業務担当（`task.can_manage_department_tasks`）、全社は `task.can_manage_company_tasks`、システムは `task.can_manage_system_tasks` を持つ人が管理する。部門・全社・システムのタスクの定義は、管理できる人だけに見せる。
- タスクのRunがアクセスできるものは、タスクの範囲で決まる（入口はタスクの画面で作り、範囲と部門はタスクと同じ）。個人のタスクは本人の権限、部門のタスクはその部門と全社のSkill・Connector、全社のタスクは全社のSkill・Connector、システムのタスクはシステム・全部門・全社のSkill・Connector（authorization.md §5.4）。定義で選ぶSkill・Connectorは使うよう指示するもので、エージェントは範囲の中のほかのものも探して使える。出口は定義で決める。
- タスクのRunは、どの起動（チャット、スケジュール・Webhook、タスクの画面（部門・全社は業務画面、システムは管理画面）からの手動実行）でもタスクの範囲で動き、自由な依頼文を受け取らない。個人のタスクはどの起動でも本人の権限で動く。0.31の「タスクに設定した社員の権限で動く」形はやめた（0.33）。
- タスクのRunは会話の文脈を引き継がない。Webhookの入口が起動するタスクは1つだけで、1つのタスクには複数の入口を付けられる。

```yaml
# 本基盤独自の設定案（概念の例）。初期の実装では、trigger は入口としてタスクの外に持ち（§4.2）、notification は
# タスクの版の項目（destination・notify_events・notify_content・notification_instructions）で持つ。
# Skillの版はタスクの変更で決め、次の変更まで変えない（Skillを公開しても切り替わらない）。
# Run受付時には、このタスクの版を固定して記録する。
task_id: invoice-check
name: 請求書チェック
skills:
  - id: invoice-check          # 請求書の確認手順と基準
    version: 5
  - id: expense-saas-webhook   # 経費精算SaaSのWebhookのpayloadの読み方
    version: 2
model_profile: standard-model
effort: auto
trigger:
  binding_id: invoice-inbound
  plugin_id: trigger.webhook
  config:
    endpoint: /api/hooks/v1/tasks/invoice-check/
    credential_ref: accounting-hook-key
    # 例はmultipart/form-dataで送る送り元（フィールドは平らな名前と値。JSONで送る送り元なら $.data.invoice.vendor_name のようにネストした場所も書ける）
    event_id: $.event_id         # 重複の判定に使う送り元のイベントID（省略時は Idempotency-Key ヘッダー、推奨の形式の event_id。どれもなければ判定しない）
    inputs:                      # 項目の取り出し（任意）。型と必須はタスクの入力の項目で決め、合わない要求は受付時に400
      - name: vendor
        path: $.vendor_name
      - name: amount
        path: $.total_amount       # フォームの値は文字で届くので、数値の項目は読み替える
      - name: invoice_file         # タスクの入力の型がファイルの項目。multipartで付けたファイルを指す（URLは取得しない）
        path: $.invoice_pdf
    max_payload_bytes: 1048576   # 本文（multipartのファイルを含む）の上限
prompt_template: |
  {{ inputs.vendor }} からの請求書（{{ inputs.amount }}円）をチェックしてください。
  受け取ったデータの全体は webhook_payload.json にあります。
  確認結果と修正版を作成してください。
output_schema_ref: invoice-check-output-v1
interaction:
  binding_id: invoice-discussion
  plugin_id: channel.teams
  destination_id: teams-accounting-review
  thread_policy: one_per_run
  open_thread_on: first_question
  reply_mode: thread_reply
  events: [run.waiting_user, run.resumed, run.completed, run.failed, run.cancelled]
notification:
  binding_id: invoice-result
  plugin_id: notification.zapier
  instructions: |              # 通知の書き方（任意。§4.3）
    差異のあった請求書だけを、取引先名と金額を添えて箇条書きにする。
  destination_id: zapier-accounting
  events: [run.completed, run.failed]
  content_mode: status_and_result
```

初期は一つのタスクに複数の起動Binding（各Bindingが起動するタスクは一つ）、最大一つのInteraction Binding、最大一つの結果通知Bindingを持たせる。対話先は人が質問へ回答する場所、結果通知先はZapier等へ確定結果を渡す場所であり、独立して設定できる。例えばTeamsで判断を確認し、完了後に同じスレッドへ報告しつつZapierへ成果物を渡す。対話を使わないフローはinteractionを省略できる。

同じSkill・プロンプトを別フローで再利用し、経理はTeams、営業はSlack、開発はDiscordのように設定する。一回の実行に複数の対話チャネルを持たせることや、任意の多宛先fan-out・固定順の複数Runのパイプラインは初期要件にしない。結果通知内容はstatus、result、status_and_resultから選ぶ。対話スレッドへの完了報告だけで足りる場合は別の結果通知を省略できる。質問が発生せずスレッドがまだない場合も、その完了報告用に一度だけ作成する。

同じスレッドへ結果も載せる場合はinteraction側の完了イベントに含める。notificationで同じ対話スレッドを指定する場合も同じ配信へ統合し、完了報告と結果の重複投稿を避ける。結果通知のためだけに別スレッドを作らない。

初期の実装では、結果の通知の設定（出口・対象イベント・通知内容・通知の書き方）をTask Definitionの版の項目として持ち、Notification Bindingを別のModelにしない（1つのタスクに1つの結果通知のため。1つのタスクに複数の通知を持たせるときに見直す。通知の書き方は§4.3）。部門のタスクはその部門の出口、全社のタスクは全社の出口、システムのタスクはシステムの出口、個人のタスクは個人の画面の通知（全員で共通の出口）だけを選べ、機密のタスクは機密の結果を送ってよい出口（と画面の通知）だけを選べる。Runは受付時に出口の版を固定し、出口を今は使えなければ（停止・削除・範囲の外・機密の結果を送れない）受け付けない。

Runは受付時のTask Definition Revisionと入口の版（TriggerReceipt）を記録し、Skill・資料・モデル設定・受け取ったpayloadとファイル・生成した依頼文とともに固定する。通知の書き方（タスクの版に含む）、通知Adapter、Interaction BindingとChannel Plugin、Destinationの版も対象に含める。設定変更は次のRunから反映し、再試行中のRunやDeliveryを新しい通知先へ暗黙に向けない。ただし、固定した出口が停止・削除・タスクの範囲の外になったか、機密の結果を送れなくなったら、配信の直前に今の版で確かめて送らない（authorization.md §7.2）。資格情報は暗号化して保存し、更新・失効は別に反映する。

通常チャットにはTask Definitionを必須にしない。既定のchat Triggerと画面内の結果表示を使い、必要に応じてタスクを指定して実行する。チャットからの起動は、「チャットから起動できる」の印（版の外に持ち、停止と同じく切り替える。システムのタスクには付けない）のあるタスクを、会話の入力欄の `/` の一覧から選び、手動実行と同じく型を決めた入力だけを渡して起動する（会話の文章は渡さない）。タスクのRunは別の会話で動き、起動した会話にはRunを指すカード（状態と最後の応答）を出す。カードは会話のRunの文脈に入れない。PipelineRunやTaskRunは追加せず、共通Runへ起動元とBindingを関連付ける。タスクの起動Pluginを増やしても、RunnerにPlugin別の業務分岐を増やさない。

### 4.2 Trigger Pluginと共通受付

Trigger Adapterは、チャット、HTTP、将来のスケジュールやメッセージキュー等の違いを吸収する。下表の処理を持ち、起動元固有の接続・認証と、全Run共通の権限・クオータを分ける。

| 契約 | Adapterの責任 | 共通基盤の責任 |
|---|---|---|
| validate_config | endpoint等の設定と対応能力を検証 | Pluginの許可とBinding公開権限を検証 |
| authenticate / normalize | 署名等を検証し、ExecutionRequestへ変換 | 検証済み主体を内部権限へ対応付ける |
| acknowledge | 保存結果に応じてHTTP応答やキューack等を返す | 受付・Run・予算予約・実行Outboxを確定 |
| activate / deactivate | 必要な購読・定時処理等を登録／解除 | Bindingの有効状態と旧版の停止を管理 |

ExecutionRequestには契約版、request_id、trigger_binding_idとrevision、起動元の検証済み主体、外部event ID、入力とhash、Artifact参照、受信時刻、必要なConversation参照を含める。認証済みという自己申告を外部payloadから採用しない。タスク（Webhookの入口が起動するタスクは1つ）とその版、実行許可（タスクの範囲。チャットからの起動は起動した人の今の権限との共通部分で、タスクの範囲と同じになる。authorization.md §6）、使うよう指示するSkill・モデル・通知先は、認証済みBindingと公開設定から解決する。必要な返信情報を持つ場合も、任意のcallback URLや送信権限として扱わない。

Control Planeがタスクの有効性、権限、Schema、ファイルへのアクセス、利用枠を検証し、TriggerReceipt・Run・Manifest・予算予約・実行Outboxを同じDB transactionで保存する。外部に受付完了を返すのはこの保存後とする。Webhookでは202とrun_idを返し、エージェントの完了までHTTP接続を保持しない。キュー型Adapterでは保存後にackする。完了後の通知方法は受信方式から独立する。

TriggerReceiptの重複キーは組織・安定したBinding ID・外部event ID等のscopeで定義し、同じキーと同じ入力なら既存Runを返す。同じキーで異なる入力は拒否する。設定版が更新されても同じ受信の再送で新しいRunを作らない。WebhookではBindingで指定した送り元のイベントID、`Idempotency-Key` ヘッダー、推奨の形式の `event_id`（どれもなければ判定しない）、チャットではclient message ID、スケジュールの入口では入口と予定時刻を使う。Webhookの重複のキーは、受けてから30日で判定に使わなくなる（下の「重複の判定」）。定時処理の取りこぼし・重複方針はAdapterの設定で明示する。

Webhook AdapterはAPIキー・署名等で認証し、URLを知っているだけの呼出しを許可しない。payloadからSkill、モデル、Tool権限、公開scope、通知Bindingを上書きさせない。ファイルはmultipart/form-dataで本文に付けて受け取り、payloadの中のURLは取得しない（認証のないURLから取れることを前提にしない。SSRFの口も作らない）。URLの取得が必要な送り元が出てきたら、Bindingに許可する取得先と取得用の資格情報を置き、受付時に取得して原本を保存する形で加える。どちらの場合も、URLを任意に辿る権限をSandboxへ与えない。

**payloadの受け取り方**：Webhookのpayloadの形は送り元ごとに異なる（SaaSの決まった形のWebhook、Zapier等で組んだJSON、自社システム）。送り元ごとのPluginを作らず、受付時に必要な項目だけをBindingで取り出し、それ以外の読み方はSkillで吸収する。Yorikiには、Zapierのような処理の流れ（変換・条件分岐・つなぎ）を組む画面は作らない。条件による振る舞いの違いはプロンプトとSkillで書く。

- **そのまま渡す（いつも）**：受け取ったpayload（JSON、フォームの値、本文のテキスト。multipartのファイルは名前・置いたパス・大きさ・SHA-256にする）を、そのまま入力のファイル（Artifact。例：`webhook_payload.json`）として保存し、Runの作業場所に置く（multipartのファイルを先に置くので、送られた同じ名前のファイルには「 (2)」が付く。同じファイルを指す項目が複数あっても1つだけ置く）。取り出さなかった項目の読み方は、Task Definitionで指定したSkillに書く（文章か、Skillに置いた読み取りのスクリプト）。payloadはデータとして扱い、プロンプトのテンプレートに丸ごと混ぜ込まない。中に指示のような文章があっても、設定や権限は変わらない。payloadの値で変わるのは、タスクの範囲のConnector（取得件数の上限を含む）の中で何を読むかだけで、出せる先はタスクの出口だけ。これは、入口を作る人が鍵を渡した送り元に認めた力として扱う（authorization.md §5.5）。型と取りうる値の制限は、取り出す項目にかける。
- **項目の取り出し（任意）**：Bindingに、取り出す項目を表で書く（タスクの入力の項目の名前と、payloadの中の場所（JSONのpath。`$.data.items[0]["vendor name"]` の形））。必須か、型（文字・数値・整数・真偽・日付・選択肢・ファイル）と取りうる値は、タスクの版の入力の項目で決め、手動実行と同じ規則で確かめる（フォームの値のように数値・真偽が文字で届いたときは読み替え、文字の項目に数値が来たら文字にする）。Bindingの版は項目の名前とJSONのpathだけを持つ。タスクの今の版にない項目の取り出しは保存できず、後でタスクから項目を消したら、受付時にはその取り出しを使わない。取り出した値はプロンプトのテンプレートに `{{ inputs.名前 }}` で埋め込める。値は文字として埋め込むだけで、式やコードとして評価しない。値は利用者の指示ではないデータなので、信頼しない内容として囲んで埋め込む（harness.md §6.3）。必須の項目がない要求と型の合わない要求は、受付時に400で断り、Runを作らない。型がファイルの項目は、multipartで付けたファイル（項目の場所は `$.フィールドの名前`）を指し、値は作業場所に置いたファイルのパス（`/workspace/input/...`）になる（手動実行でもファイルを付ける）。JSONの値（URL等）はファイルの項目の値にしない。設定画面では、サンプルのpayloadを貼ると、取り出した値（受付で断る要求なら項目ごとの誤り）と重複の判定のキーを表示して確かめられる（保存していない設定でも試せ、何も保存しない）。埋め込んだ後のプロンプトも表示する。初期の実装：試すのは入口ごとの操作で、そのタスクを管理できる人が使う。送らなかった設定は今の版の値で試す。サンプルはJSONだけで試し（フォームの値・multipartは試さない）、型がファイルの項目は試せないことを示す。試した結果として受付の判定（受け付ける・断る・確かめられない）を返す。判定は受付と同じ順（入口の停止 → payload → 前の受付との重複 → 入口の受付頻度 → タスクの状態とRunを始められるか → 項目）で、受付と同じ処理を使う（何も作らず、行もロックしない）。同じ要求なら前のRunを返すと示し、同じイベントIDで違う内容なら断る。ほかに断る理由がなく、値のない必須のファイルの項目か、保存のときの検査に通らない定義があれば「確かめられない」とする。保存できない取り出し（同じ項目を2回・タスクにない項目・数の上限）は、保存と同じく400にして試さない。断る要求では、埋め込んだ後のプロンプトを作らない。入口の作成では名前だけを決め、受け取り方は作った後にサンプルで試しながら決める。
- **Bindingに置くもの**：Runを作る前にサーバーが決めることだけを置く。受け口と認証（鍵か署名と、署名の形）、重複の判定に使う送り元のイベントIDの場所（任意）、項目の取り出し（任意）、payloadの大きさの上限（multipartのファイルを含む。既定1MiB・最大10MiB。multipartのファイル以外の値の合計は、Djangoのフォームと同じ上限（`DATA_UPLOAD_MAX_MEMORY_SIZE`。既定2.5MiB）まで。超えたら413で、大きな文章はJSONで送るよう案内する）。ファイルの項目ごとの形式・大きさの制限は持たない。ファイルの数は、最初の発言に付けられる添付の数（`YORIKI_ATTACHMENTS_PER_MESSAGE`）からpayloadのファイルの分を引いた数まで。1時間あたりの受付回数の上限（任意）は版の外に持つ（下の「入口ごとの受付頻度」）。
- **重複の判定**：重複のキーは、Bindingで指定した送り元のイベントID、要求の `Idempotency-Key` ヘッダー（Standard Webhooksの署名の入口では、ないときは `webhook-id` ヘッダー）、推奨の形式の `event_id`（Bindingでイベントの場所を指定していないときだけ）の順に使う。イベントIDと `Idempotency-Key` は出所を付けて分ける（同じ値でも別のキー）。本文の内容（hash）だけではキーにしない（同じ内容の別の出来事を、再送と区別できないため）。同じ内容かは、JSON・フォームの値を並び順と空白によらない形にしたhash、テキストを本文のhashで判定し、multipartのファイルは名前・大きさ・中身のSHA-256で比べる（置いたパスは比べない。multipartの要求のhashには形式の印を付け、ファイルの記述と同じ形の辞書をJSONで送っても同じ内容にしない）。重複は入口ごとに判定する（鍵を作り直しても同じ入口なら同じ）。入口をまたいでは判定しない（送り元ごとにイベントIDの付け方が違い、別の出来事を同じと誤るため）。同じ送り元の鍵を替えるときは、入口を増やさず鍵を作り直す。同じキーと同じ内容なら前のRunを返し、同じキーで違う内容は409で断る。Bindingの版でイベントIDの場所を変えた後も、前の版の場所で取り出したキーで同じ内容の受付があれば前のRunを返す（違う内容で断る判定には今の版のキーだけを使い、前の版のキーで同じ内容の受付が見つかれば、今の版のキーが別の受付と重なっていても前のRunを返す）。どれもない場合は重複の判定をせず、届くたびに新しいRunを作る。この場合は、送り元が再送すると二重に実行されることを設定画面に表示する。重複のキーは、受けてから30日で判定に使わなくなり、それより後に同じキーが届いたら新しい要求として受け付ける（イベントIDを使い回す送り元で409が続かないように。主な送り元の再送は数日で止まる。日数は固定）。受付の記録とキーは残し、受付の履歴にも出す。
- **失敗を必ず知らせる**：Webhookで起動するタスクは、失敗を知らせる先を必須とする（`run.failed` を含む結果通知か、対話のチャネル）。ないTask Definitionは保存できない（初期の実装：Webhookの入口の作成・変更と、入口のあるタスクの保存で、`run.failed` を含む結果通知がなければ断る。この確認を入れる前に作った入口の受付は止めない）。受付時の202にはrun_idを含め、鍵の入口の送り元は同じ鍵で状態を確かめる口（`GET /api/hooks/v1/tasks/{task}/runs/{run_id}/`。その入口が受け付けたRunだけについて、状態（Runの状態の名前。`queued` 等）と、失敗・取消なら終わり方の名前（harness.md §4.3。`step_limit` 等）だけを返す。エラーの本文やログ由来の情報は、鍵の持ち主に返さない。authorization.md §7.1）でも結果を確かめられる（署名の入口では使えず、失敗の通知先で知る）。画面は、これらを入れるふつうのフォームと項目の表にする（項目の場所はJSONのpathを文字で入れる）。
- **推奨の形式**：送る形を決められる送り元（Zapier等）向けに、Yorikiの推奨の形式（`event_id`、`message`、`inputs`、`files`）を示す。この形式で送れば、重複のキー（`event_id`。Bindingでイベントの場所を指定していないとき）と項目の取り出し（`inputs` の値をそのまま入力の値にする。Bindingで取り出しを指定していないとき）とファイルの取り込みはBindingの設定なしで行う。フォームの値・multipartでは、`inputs[名前]` のフィールドを `inputs` の値として読み（`inputs` という名前の値も送られていれば、どちらも送られた名前のまま残す。型がファイルの項目には `inputs[名前]` でファイルを付ける）、項目に結び付かないファイルは `files` のフィールドで付ける（付けたファイルは、どのフィールドのものもすべて作業場所に置く）。タスクの入力の項目にない名前が `inputs` にあれば400。`message` は他の値と同じくpayloadのファイルに残るデータで、依頼文としては扱わない（入口は自由な依頼文を受けない。authorization.md §6）。推奨であり、必須にはしない。
- **署名**：`Authorization` ヘッダーを付けられない送り元（SaaSのWebhook等）のために、鍵の代わりに本文の署名で認証できる。鍵か署名かは入口を作るときに選び、後から変えない（替えるときは入口を作り直す）。署名の形は次の2つで、どちらもHMAC-SHA256。
  - 本文の署名：本文の署名を、入口で決めたヘッダーに入れる形（GitHub・Shopify等）。入口の版にヘッダーの名前、署名の書き方（hexかbase64）、前に付く文字（例 `sha256=`）を持つ。時刻は確かめない（再送は重複のキーで防ぐ）。
  - Standard Webhooks：`webhook-id`・`webhook-timestamp`・`webhook-signature` のヘッダーを使う形。`<webhook-id>.<webhook-timestamp>.<本文>` の署名を `v1,<base64>` で受け取り（空白で区切って複数あれば、どれかが合えばよい）、時刻が今から前後5分を超えていたら断る。秘密は `whsec_` で始まるbase64の形。
  - 署名の秘密は、送り元が作ったものを貼るか、Yorikiが作って一度だけ表示する（作り直しも同じ）。暗号化して保存し、保存した後は画面にもAPIにも出さない。作り直すと、前の秘密はすぐに使えなくなる。
  - 受け口のURLは鍵の入口と同じ（タスクごと）。`Authorization` ヘッダーがなければ、そのタスクの署名の入口を順に照らし、署名が合った入口への要求とする。どれにも合わなければ401にする。署名は本文の全体で確かめるので、本文を入口の上限まで読んでから確かめる（読むのは、そのタスクの署名の入口の上限のうち最も大きいものまで）。
  - 状態を確かめる口は鍵の入口だけで使う（署名の入口の結果は、失敗の通知先で知る）。
- **入口ごとの受付頻度**：Webhookの入口に「1時間あたりの受付回数の上限」を持てる（1つのタスクに複数の送り元があるときに、1つの送り元がタスク単位の上限（§9.3）を使い切らないように）。版の外に持ち、タスクを管理できる人が決める。空なら無制限（既定は持たない）、値は1以上。数えるのは、その入口が直近の1時間に受け付けた要求（同じ要求の再送で前のRunを返したものは数えない）。超えるなら429で断り、payloadは残さず、重複のキーも記録しない。判定は重複の判定の後で行う（再送には前のRunを返す）。上限に達したことは通知しない。
- **入口の名前**：1つのタスクの中では、入口の名前を重ねない（消した入口は除く）。
- **受け付ける形式と実行主体**：本文はJSON、フォームの値（JSONにしてファイルに置く）、multipart/form-data（ファイル以外はフォームの値と同じ。ファイルは作業場所に置く）、テキスト（`webhook_payload.txt`。項目は取り出せない）を受け付ける。JSONは `+json` の形式も受け付け、`NaN`・`Infinity`・`1e999` のような標準でない数は400で断る。multipartで、同じ名前のフィールドに文字とファイルを一緒に送ったもの、置換文字を含む名前（RFC 2231の `filename*=` 等）、不正なUTF-8の値は400で断る（違う値が同じに読まれないように）。認証は入口ごとに鍵か署名（上の「署名」）を選ぶ。鍵は `Authorization: Bearer <鍵>`（鍵は作成時と作り直したときに一度だけ表示し、DBにはSHA-256と見分け用の先頭だけを保存する。鍵はURLに入れない（アクセスログや送り元の履歴に残るため））。Runの実行主体（`Run.owner`・会話の持ち主）は、ログインできないシステム用のユーザーにする（利用量の記録と実行時の文脈の名前に使い、権限の判定には使わない）。受付の応答は、受け付けたら202、同じイベントの再送には前のRunを200（前のRunを削除していれば、`run_id` を空、状態を `deleted` にする。§8）、形と項目の誤りは400（項目ごとの誤り）、鍵・署名がないか正しくなければ401、別のタスクのURLは、あるかどうかも見せず404、停止中の入口は403、入口ごとの受付頻度の上限と、タスク単位の受付頻度の上限（§9.3）に達しているときは429（同時実行数の上限では断らずに空き待ちにする。§9.8）、同じイベントIDで違う内容とタスクを今は実行できないときは409（理由はタスクの中身を含むので送り元には返さず、ログに残す。認証の後に鍵の作り直し・停止・版の変更があれば、受付のtransactionの中で確かめ直して断る。断った要求のpayloadは残さない）、上限を超えた本文は413、受け付けない形式は415。

取り出した項目の誤りは受付時に400で返せる。それ以外の形の誤りに気づくのはRunを始めた後になり、送り元には受付時に202を返しているので、読み取れなかった場合（Skillの読み取りのスクリプトで形を確かめて合わなかった場合を含む）は、Runの失敗として、必須にした失敗の通知先へ知らせる。

**スケジュールの入口**（0.82）：決まった時刻にタスクを起動する入口。個人・部門・全社・システムのタスクに付けられ（個人のタスクの入口はスケジュールだけ）、作る・変えるのはタスクを管理できる人（個人のタスクは本人）。Webhookの入口と同じく、作るときに起動するタスクを1つ決めて付け替えず、1つのタスクに複数付けられる。鍵は持たない。

- **時刻の指定**：画面では、よく使う形（毎時（分）・毎日・平日・毎週（曜日）・毎月（日）と時刻）を選ぶか、cron式（5項目。分・時・日・月・曜日）を書く。保存はcron式にそろえ、基盤のタイムゾーン（`YORIKI_TIME_ZONE`）で解釈する。入口ごとのタイムゾーンと祝日は持たない。画面には、次に動く時刻を数回分出す。
- **入口の版に置くもの**：cron式、入力の値（タスクの入力の項目ごとの固定の値。ファイルの項目には値を渡せないので、必須のファイルの項目があるタスクでは受付で断る）、個人のタスクでは「個人Connectorを無人で使う」（下）。
- **起動**：スケジュールはPluginにせず本体に置く（Adapterで吸収する起動元ごとの違いがないため）。入口ごとにQ2のScheduleを作らず、1分ごとのSchedule 1つ（`fire_schedules`）が、予定時刻を過ぎた入口を探してRunを作る（入口に次の予定時刻を持つ）。重複のキーは入口と予定時刻にする（同じ予定で二重にRunを作らない）。Workerが止まっていて予定を過ぎた分は、最新の1回だけ動かし、それより前は飛ばして、飛ばした回数を受付の記録に残す。版を保存したら、次の予定時刻を今から計算し直す。入口の停止中の予定は飛ばす（記録しない）。
- **最初の発言**：Webhookと同じく、型を決めた入力だけを渡し、スケジュールで起動したことと予定時刻を添える。
- **実行主体**：部門・全社・システムのタスクはシステム用のユーザー（Webhookと同じ）、個人のタスクは持ち主（本人の権限で動くため）。
- **失敗を知らせる先**：Webhookと同じく必須にする（`run.failed` を含む結果通知か、対話のチャネル）。個人のタスクでは画面の通知の出口になる。
- **始められなかったとき**：Runは作らず、受付の記録に理由を残して、入口の画面の受付の履歴に出す。理由は、入力の誤り、出口や定義で指示したもの（Skill・Connector・モデル）が使えない、実行回数・受付頻度・予算の上限、空き待ちの数の上限（§9.8）、個人Connectorの再接続が必要、無人で使う設定がない、等。画面の通知（Runを持たず、受付の記録を指す。押すと入口の画面を開く）も送る。宛先は、個人のタスクなら本人、部門・全社・システムのタスクなら入口の今の版を保存した人（今もタスクを管理できるときだけ）。同じ入口で同じ理由が続くときは、最初の1回だけ通知する。タスクの停止中は「停止中で動かさなかった」と記録するが、通知しない（人が意図して止めているため）。タスクの削除と、個人のタスクの持ち主の無効化では、記録も通知もしない。Runを持たない受付の記録は、受けてから30日で消す（§8）。
- **個人Connectorの無人の実行**（authorization.md §6）：個人のタスクの定義で個人Connectorを選んでいて、本人がスケジュールの入口を作る・変えるときに「個人Connectorを無人で使う」を有効にしていなければ、受付で断る（上の「始められなかったとき」と同じ扱い）。許可はスケジュールの入口ごとで、外せば次の予定から断る。

chat Adapterでは、新規依頼、既存Runへの追加指示（人が起動したRunで、起動した本人からのものだけ）、確認への回答を共通の会話処理へ渡し、全メッセージで新規Runを作らない。外部起動でも、対話のBindingがあるタスクでは確認が必要ならWAITING_USERとし、設定した外部スレッドで回答できる。外部スレッドではチャネル参加者なら誰でも対応できる。対話のBindingのないタスクでは尋ねず（`ask_user` を出さない）、置いた前提を結果に書かせる（harness.md §7.5・§10.3）。人が回答しても元のRunの権限は増やさない。Channel Pluginからの返信は新規ExecutionRequestではなくConversationInputとして、既存Run・ClarificationRequest・UserInstructionへ振り分ける。

### 4.3 Notification Plugin・通知の書き方と完了イベント

作業完了の記録、通知する内容、通知する経路を分ける。Run完了はControl Planeが確定する共通イベントであり、エージェントが通知の書き方に従って自由に宣言するものではない。

| 要素 | 責任 |
|---|---|
| RunOutcomeEvent / ResultEnvelope | 作業の確定状態、結果、成果物参照を保持する。既存RunEventを利用できる |
| 通知の書き方 | 業務に合う要約・文面・項目整理・成果物選択の手順。タスクに書き、業務のRunの最後にエージェントが従う。必要なタスクだけ設定する |
| Notification Binding | Plugin、通知の書き方、通知イベント、content_mode、Destination、許可項目を固定する |
| Notification Adapter | 共通イベントと結果から送信用データを作り、指定経路で配信する |
| Delivery Dispatcher | Outbox、配信試行、再試行、結果記録を共通管理する |

Notification Pluginは、Adapterと既定の通知の書き方の雛形を同梱できる（§3.11）。利用者は「Zapierへ業務結果を渡す」「画面内に完了を通知する」等の候補から選ぶ。通知の書き方だけを変えて要約方法を変えることも、通知Pluginを差し替えて経路を変えることもできる。Pluginの設定Schemaと対応イベント・成果物方式に適合する組合せだけを公開する。

```python
# エージェントが呼ぶ管理Tool。送信内容の候補を登録する（宛先・イベントは指定できない）
prepare_notification(
    message="請求書3件を確認しました。差異は1件で、確認が要ります。",
    files=["/workspace/output/report.xlsx"],  # 業務結果のファイルの項目が指すものから絞るだけ。省けばすべて
)
```

エージェントは通常の業務Run内で、通知の書き方に従って要約等を作り、この管理Toolへ候補を渡せる。ToolはRunに固定した通知の設定と、業務結果のファイルの項目で指した成果物の中からの選択だけを受け付ける（項目のSchemaは置かない。下の「通知の書き方（初期の実装）」）。任意のURL、別のDestination、未許可のマスターを追加させない。完了前の候補は送信せず、Runの業務結果と成果物が確定した後だけ配信対象にする。通知の書き方を変えても、送信権限とAdapterコードは変更できない。

業務結果Schemaと成果物保存の検証後、Runの完了状態・共通イベント・通知Bindingに対応する配信Outboxを同じDB transactionで確定する。エージェントが通知Toolを呼ばなくても、設定済みの完了通知を登録する。Tool候補と自動通知は同じ配信キーにまとめる。

業務結果の検証と通知文面の整形は別に扱う。業務結果が未完成ならRunを完了させない。一方、通知の整形の失敗だけで完了済みの業務を失敗に戻さない。通知候補がない・不正な場合は、状態、run_id、許可済み結果・成果物参照を含む標準形式へフォールバックする。Adapterがその標準形式を受け付けられない場合は配信失敗として保持し、最低限の完了状態は画面で確認できる。失敗・取消の通知にもLLMを必須にしない。

content_modeがstatusなら完了状態と許可された結果確認先、resultなら業務結果・成果物、status_and_resultなら両方を配信する。外部からイベントを識別できる最小の状態・event_idはどの形式にも含める。失敗時は利用可能な情報だけを載せる。画面内の履歴・成果物表示は通知Pluginから独立して維持する。

**通知の書き方（初期の実装）**：Notification Bindingを別のModelにせず、タスクの版に通知の書き方の文（`notification_instructions`。任意、4000文字まで）を置く（1つのタスクに1つの結果通知のまま）。0.35までは通知の手順をSkill（通知Skill）として固定していたが、中身はタスクごとに決まる整形の手順で、Skillとして使い回す場面がなく、Skillを別に作って公開する手間だけが増えるので、タスクに書く形にした。通知の書き方を置けるのは、出口があり、完了（run.completed）を通知し、通知内容に業務結果を含むタスクだけで、Toolを使えるモデルが要る。タスクのRunは、受付時に通知の書き方をManifestに固定し、最初の発言に `<notification_instructions>` で添えて、`prepare_notification` を出す（`submit_result` の説明と結果の文も「確定した後に `prepare_notification` を呼ぶ」にする）。通知の書き方はタスクを管理する人が書いた定義なので、依頼文のテンプレートと同じく信頼しない内容の囲みには入れない。受付時にモデル設定の今の版がToolを使えなければ、通知の書き方は伝えず、`prepare_notification` も出さずに標準の形で送る（通知のために業務を止めない）。`prepare_notification` が受けるのは、通知の文章（`message`。2000文字まで）と、渡すファイルの絞り込み（`files`。業務結果のファイルの項目で指したものの中からだけ選べ、省けばすべて、空ならなし。業務結果が指していないパスは、選べるパスの一覧を添えて断る）だけで、宛先・イベント・送り方は変えられず、渡すファイルも増やせない。業務結果のSchemaがあるRunでは `submit_result` の後にだけ受け付け、もう一度呼べば置き換える（候補は `Run.notification`。`submit_result` で業務結果を確定し直したときと、追加の指示で業務結果を取り消すときは、前の結果から作った候補なので消す。作り直さなければ標準の形で送る）。`prepare_notification` を同じ誤り・同じ引数で繰り返しても、ほかのToolのようにRunを失敗にはせず、そのRunではもう出さずに（記録に印を残し、別のAttemptでも出さない）、前に決めた候補か標準の形で送る。完了の配信を作るとき（Outbox）に、候補があれば送る内容に `notification`（`{"message": ...}`）を載せて `files` を絞り、なければ（呼ばなかった・形が正しくない）`notification` をnullにした標準の形で送る。候補は完了のイベントにだけ使い、失敗・取消の通知には載せない。会話からの `request_delivery` は作らない（下の段落）。

会話のRunの出口は依頼した人への応答だけで、当面は会話から配信しない（authorization.md §7）。将来、会話で「この結果を送って」と明示して配信できるようにするときは、利用者本人の送信の権限で宛先を判定し、確定済みResultEnvelopeに対して共通のrequest_delivery Toolを使う別操作とする。操作に指定された許可済みBindingだけを使い、operation keyで再送を重複登録しない。受付時にはdelivery_idと待機状態を返し、実際の配信前に送信済みと表示しない。

### 4.4 配信Adapterと成果物の受渡し

Adapterはvalidate_config、validate_destination、prepare_payload、deliverを実装する。prepare_payloadは確定済みイベント・結果・通知候補を受け取り、LLMを再実行せずに経路固有の形式へ変換する。deliverは受付結果、外部message ID、エラー種別、再試行可否・推奨時刻を返す。共通基盤が再試行上限と監査を管理する。宛先検証、Secretの参照、外部通信は管理側だけで行う。

| 初期Adapter | 完了通知 | 結果・成果物 |
|---|---|---|
| in_app | ユーザーの通知欄に登録 | 認証を要求する画面（タスクのRunの画面）への参照 |
| webhook | 設定したendpointへ共通イベントをPOST | JSON結果と許可済みファイルの取得URL |
| zapier | Catch Hook向けの形式に整形して送信 | 結果項目と、後続Zapが取得できるファイルURL |

Zapier Adapterは汎用Webhook Adapterの送信処理を再利用できる。Teams・Slack・Discordは4.6〜4.7節の双方向Channel Pluginを初期対象とし、その送信部分も同じNotification Adapter契約で動かす。将来ほかの送り先を追加するときも、Runの完了処理を変更せずAdapterと設定Schemaを追加する。通知先はendpointに限定せず、登録済みユーザー・channel・宛先等をDestinationとして表す。最初から全経路の実装や多宛先配信を要求しない。

ResultEnvelopeはresult_id、run_id、タスク版、結果Schema版、確定データ、Artifact ID・ファイル名・MIME・サイズ・SHA-256を持つ（目標の形。初期の実装で送る内容は下記）。共通イベントには安定したevent_id、event_type、発生時刻、結果参照を持たせる。有効期限付きURLは配信時にArtifact Serviceへ発行を依頼し、永続的なArtifact IDと区別する。内部ログ、会話全体、Skillの原本は自動的に結果へ含めない。

Zapierでファイルとして使うURLは、追加ログイン不要で直接取得できる必要がある。対象ファイルに限定した期限付きURLを発行し、社内SSOの画面URLを渡さない。どの保存先でも、出口へ渡すのはAPIのtoken付き取得経路だけにする。APIは取得のたびにtokenと出口が有効かを確かめ、S3保存時は確かめた後にごく短い期限（例：1分）の署名付きURLへリダイレクトしてよい（出口を止めたらすぐ取得できなくするため。authorization.md §7.1）。保存Backendを切り替えても、通知の候補はArtifactのパスを扱い続ける。取得経路の到達性と期限は配信設定時に検証する。

**webhook・zapierのAdapter（初期の実装）**：共通の形（`version`、`event_id`、`event_type`、`occurred_at`、`run`（id・状態・失敗のコード・日時）、`task`（id・名前・版）、通知内容が業務結果を含むときは `result`）をJSONでPOSTする（`version` は送る内容の形の版で、今は1。項目を足すだけなら上げず、受け手の読み方が変わるときに上げる）。失敗の理由の本文は含めない（決まった失敗のコードだけ。authorization.md §7.1）。要求には [Standard Webhooks](https://www.standardwebhooks.com/) の形の署名（`webhook-id`・`webhook-timestamp`・`webhook-signature`。鍵は出口ごとに作り、作成時と作り直したときに一度だけ表示する。鍵は版に入れないので、作り直した後は、まだ送っていない配信も新しい鍵で署名する）を付け、受け手が送り主とイベントを確かめられるようにする。送り先はhttpsだけで、名前を引いた先に1つでもプライベート・ループバック・リンクローカル等のアドレス（許したネットワークの外のもの）があれば、登録時にも送信時にも断る（IPv4とIPv6の両方に解決される名前は、どちらも許されている必要がある）（SSRF対策。社内のシステムへ送る導入先は、基盤管理者が `YORIKI_DELIVERY_ALLOWED_NETWORKS` で許すネットワークを指定する）。送るときは確かめたアドレスに接続を固定し（TLSの証明書は元のホスト名で確かめる。複数のアドレスは、つながらないときだけ名前を引き直さずに順に試す。1回の送信で3つまで）、応答の本文は読まず、リダイレクトは辿らない（3xxは失敗）。Zapierの出口は、送り先をCatch HookのURL（`https://hooks.zapier.com/hooks/catch/…`）に限る。画面の通知からは、タスクのRunの画面（§11.9。結果・成果物・配信の状態を見て、通知を再試行する）へ移れる。出口へ送る内容には、まだ画面へのリンクを入れない（送り先の受け手がその画面を見られるとは限らないため。リンクを入れるときは、通知の内容の `status` 側に加え、`result` と `status_and_result` の違いにする）。

**成果物の受渡し（初期の実装）**：出口へ渡すのは、業務結果のSchemaのファイルの項目（ルートの項目に `"format": "file"`。値は `/workspace/output` の中のパス。harness.md §10.5）で指した成果物だけにする（Runの成果物すべては渡さない）。送る内容の `files` に項目名・ID・ファイル名・MIME・サイズ・SHA-256を入れ、取得用のURL（`/api/files/<token>/`）と期限（`url`・`expires_at`）は送るたびに発行して足す（送り直しでも新しいURLにし、`event_id` と業務結果は変えない。前のURLも期限までは使える）。通知の内容が `status` なら `files` を入れない。明示的に消した成果物は、`url` を空にして送る。URLは1時間・3回まで使え（GETだけ。HEADでは回数を使わせない）、tokenはハッシュだけを保存し、nginx・uvicornのアクセスログにも残さない。取得のたびに、期限・回数と、配信の出口とタスクが今も使えるか（停止・削除・範囲・機密）を確かめ直す。汎用のWebhookの出口では、出口の署名の鍵を `Authorization: Bearer` で求める（URLだけが受け手のログ等から漏れても取得させない。Zapierはファイルの項目のURLを自分で取りに来るのでヘッダーを付けられず、URLだけで取得する）。取得は日時・IPアドレス・User-Agentを記録し、配信の履歴でタスクの管理者が見られる（返す前に保存先にあるかを確かめ、ない・読めなかった取得は、返さなかったとして記録し、回数に数えず503を返す。「返した」は確かめたうえで返し始めたことで、nginx・S3から送る途中の失敗はapiからは分からないので記録しない。受け手は回数の範囲で取り直せる。断った取得は理由を付けて記録し、取得した側には理由を見せない（鍵がないだけなら受け手が直せるように401、それ以外は404））。URLの元は `YORIKI_PUBLIC_URL`（未設定なら、ファイルを渡す配信は失敗にする）。S3に保存したものは、確かめた後に60秒の署名付きURLへリダイレクトする。

**in_appのAdapter（初期の実装）**：送り先のURLを持たず、受け手の通知欄に通知（タスクの名前とRunの状態と、送る内容にあれば、通知の書き方に従ってエージェントが決めた通知の文章。業務結果・成果物は載せない）を載せ、受け手の画面へログインユーザー宛ての通知（`notification`。realtime.md §3）で知らせる。受け手は送るときに決める：個人のタスクは持ち主、部門・全社・システムのタスクの手動実行は実行した人、チャットから起動したRunは起動した人、入口から動いたRunはタスクを管理できる人全員。同じ配信を同じ人へ二度載せない（送り直しても重ならない）。どれも、今もRunの結果を見られる人（Runを実行したときのタスクの範囲と部門で今も管理できる人と、チャットから起動した人。authorization.md §7.1）に限り、いなければ配信の失敗にする。通知欄は、送った後に権限を失った人には見せない（Runの結果を見られる人で絞る）。認証の要る画面の中だけで、Runの結果を見られる人にだけ見せるので、出口の機密のフラグがなくても機密のタスクに使える（通知の文章が機密の情報を含んでも、受け手はもともとそのRunの結果を見られる人だけ）。個人のタスクの出口は、全員で共通の画面の通知を1つだけYorikiが作る（最初に選ぶときに作る。管理の画面では扱わない）。通知のボタン（未読の数）はサイドバーに置き、通知欄では通知の文章を3行まで表示する。

Destinationは接続情報、資格情報、許可scope、対応内容、timeout、再試行方針を管理する（初期の実装では、版に入るのはURLと機密のフラグで、署名の鍵と範囲は版の外、timeoutと再試行の方針は定数）。送信前にも有効性を再確認し、失効した宛先には再送しない。URL型Adapterは登録時・接続時に許可範囲とredirect先を検証する。ZapierのHook URL等をLLMや通常ログへ露出しない。通知Pluginの追加によってSandboxの通信制限を緩めない。

### 4.5 実行状態と通知の再試行

RunのCOMPLETEDは業務結果と成果物の確定を表す。Deliveryは配信待ち、配信中、受付確認済み、再試行待ち、失敗、確認待ち（送った後に応答が失われる等で、届いたか分からない。自動では送り直さない）、取消を別に保持し、「処理完了・通知失敗」を表現する。保存済み結果を使って配信だけ再試行し、エージェントの実行や通知の文章の作成をやり直さない。通信ごとの送信内容・URL有効期限はDeliveryAttemptへ記録し、再送でURLを更新してもevent_idと業務結果は維持する。

配信キーはrun_event_id、Notification Binding Revision、Destination Revisionから作る（初期の実装は、通知の設定をTask Definitionの版の項目にし、Runがその版を固定するので、配信キーはrun_event_idとDestination Revisionの2つ（`uniq_delivery_key`）。通知の書き方で作った候補も同じ配信に載せる（§4.3）。Notification Bindingを別のModelにするとき（1つのタスクに複数の通知を持たせるとき）に、その版をキーに加える）。同じ完了イベントの自動通知とTool候補を統合でき、確認待ちが複数回発生しても別のRunEventとして通知できる。対話用の送信もInteraction Bindingから解決した送信Bindingとthread参照を使い、同じDelivery／Outboxで管理する。質問ごとにClarificationRequestのID・世代を持つ別イベントとする。同じイベントを同じ対話スレッドへ送る設定が重複した場合は一つの配信へ正規化する。手動送信は別のoperation keyを持つ。外部送信で、受付後に応答が失われる等、送ったかどうか分からない障害では、自動で送り直さず確認待ちにする（authorization.md §6）。受信側のevent_idによる重複処理は補助として使い、exactly-onceとは表現しない。

Adapterが分類した一時的な障害、timeout、429、再試行可能な5xx等は上限付きbackoffで扱う（初期の実装：名前を引けない・つながらない・接続の時間切れ・408・425・429・500・502・503・504を、1分・5分・15分・1時間・3時間の間隔で、合わせて6回まで送る。送り先の `Retry-After` が長ければ3時間までそれに従う。それ以外の4xx・3xxは失敗。送った後の応答の時間切れ・接続の切断と、配信中にWorkerが止まって持ち時間（2分）が切れたものは「確認待ち」にし、自動では送り直さない（切れた後に受付確認が遅れて届けば、受付確認済みにする）。失敗・確認待ち・取消の配信は、Runのログを見られる人（実行したときの範囲と部門を管理できる人）が送り直せる（保存した内容を送る。回数の上限は送り直したところから数え直す。HTTPには送信全体の期限がないので、前の送信が終わるか、Q2がWorkerを止める時間（`Q_CLUSTER_TIMEOUT`、1時間）を過ぎるまでは送り直さない））。権限・設定・形式エラー等は原因を表示する。通知Pluginの停止や未対応版の検出時は対象Deliveryを保持し、別方式へ勝手に送らない。通知設定を変更して過去結果を送り直す場合は、管理権限を検証した新しい配信操作として元の履歴と関連付ける。

Webhookの2xxは送信先の受付確認であり、後続Zap等の業務完了ではない。in_appは通知欄への保存、将来のAdapterはそのサービスの受付を、それぞれ明示する。外部の処理完了まで追う場合は別の認証済み結果返却経路を設計する。

run.failed、run.cancelled、run.waiting_user等はBindingで選んだイベントだけを同じDestinationへ送る。Conversationのリンクには通常の社内認証を要求し、外部配信用のファイルURLとは分ける。完了通知と結果配信を同じイベントで扱う場合、初期構成では一つのDeliveryで両方を届ける。

### 4.6 フローごとのTeams・Slack・Discord設定

最初の双方向対話Pluginはchannel.teams、channel.slack、channel.discordの三つとする。フローの設定ではチャットツール、登録済み接続、チーム／Workspace／サーバー、チャネルを選ぶ。同じSkill・プロンプトでも、フローごとに別の対話先を設定できる。表示名は選択用とし、実行時には不変のprovider IDを使う。

| Plugin | フローで指定する場所 | Runごとに保持するスレッド参照 |
|---|---|---|
| Teams | 接続先tenant・team・channel | conversation参照、root message ID等、Adapterが必要とするthread参照 |
| Slack | 接続先Workspace・channel | channel IDと親メッセージのthread_ts |
| Discord | 接続先guild（サーバー）・channel | thread channel IDと必要な親メッセージID |

接続アプリ、資格情報、API権限は連携の管理者が登録する。チャネルも、連携の管理者が受信者を確かめて、範囲付きの出口（対話の連携を含む）として登録する（authorization.md §5.5）。フロー編集者は、タスクの範囲に許された出口から選ぶだけで、接続やチャネルを直接指定しない。LLMや外部payloadが宛先を指定し直すことはできない。初期検証対象はTeamsの標準チャネル、Slackのアプリが参加したチャネル、Discordのテキストチャネル内スレッドとする。共有・特殊・非公開チャネル等はPluginが対応能力と必要条件を明示し、未検証の種類を選択できないようにする。

4.1節のdestination_idが参照する登録情報の概念例を示す。IDは例示であり、実際の宛先は接続アプリで確認したものを登録する。

```yaml
destinations:
  teams-accounting-review:
    provider: teams
    connection_ref: teams-corporate
    address:
      tenant_id: example-tenant-id
      team_id: example-team-id
      channel_id: example-teams-channel-id
  slack-sales-review:
    provider: slack
    connection_ref: slack-corporate
    address:
      workspace_id: example-workspace-id
      channel_id: example-slack-channel-id
  discord-development-review:
    provider: discord
    connection_ref: discord-corporate
    address:
      guild_id: example-guild-id
      channel_id: example-discord-channel-id
```

利用者の基本操作は「チャネルの誰かが質問のスレッドへ普通に返信する」とする。そのため、送信用Webhookだけではなく、返信イベントを受信するアプリ／Botを配備する。導入時に、投稿、スレッド作成、メンションなし返信の受信、質問への対応付けを実際の接続先で検証する。

Teamsではチャネル内のスレッド参照を保存して返信する。通常のチャネル発言をメンションなしで受け取るにはChannelMessage.Read.Group等の適切なRSC権限と導入時の同意が必要になる。対象team・channelを限定して使用し、プラットフォームから広く届くイベントも登録済みスレッド以外は業務入力にしない。[Teamsのチャネル会話](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/conversations/channel-and-group-conversations)、[メッセージ受信権限](https://learn.microsoft.com/en-us/microsoftteams/platform/agents-in-teams/enable-receive-all-chat-messages)を参照。

Slackでは親メッセージのthread_tsを保存し、以後の投稿を同じ親に紐づける。Events APIの適切なmessage購読とscopeを設定して返信を受け取り、HTTPまたはSocket Modeで配備する。[投稿API](https://docs.slack.dev/reference/methods/chat.postMessage/)、[Events API](https://docs.slack.dev/apis/events-api/)を参照。

Discordではthread channelを作成・保持し、BotがGatewayでメッセージを受け取る。通常の返信本文を使う構成ではMESSAGE_CONTENT intentと、その時点で必要な有効化・審査条件を満たす。threadへの閲覧・投稿権限も確認する。[Threads](https://docs.discord.com/developers/topics/threads)、[Gateway](https://docs.discord.com/developers/events/gateway)を参照。

普通の返信を受け取れない接続をthread_replyとして有効化しない。組織の設定上その権限を付与できない場合だけ、明示的に別モードとしてメンション付き返信または認証済みWeb画面からの回答を選べるようにする。質問文には実際に使える回答方法を表示する。

**初期の実装（Slack）**：Channel Pluginは拡張種別 `channel` のAdapter（§3.11）として作り、最初はSlack（`yoriki.channel.slack`）だけにする。Discord（`yoriki.channel.discord`。GatewayのためのChannel-listenerを含む）は、続けて同じ契約に足した（下の「Discord」）。Teamsは後で足す。

- **接続**（ChannelConnection）：Slackのアプリ1つ（1つのWorkspace）を1つの接続とし、Bot tokenとSigning secretを暗号化して持つ。連携の管理者が作り、範囲を持たない（使ってよい範囲は出口が持つ）。作るときと資格情報を変えるときに、Slackの `auth.test` で接続を確かめ、Workspaceのteam IDとbotのuser IDを保存する（受信の照合とbot自身の投稿の除外に使う）。停止できる。
- **対話の出口**：チャネルは、今の出口（Destination）の1つの種類（extensionは `yoriki.channel.slack`）として登録する。範囲・部門・停止・機密の結果を送ってよいかは今の出口と同じで、版はURLの代わりに接続とchannel IDを持つ（表示名は選ぶためだけに使い、実行時はIDを使う）。登録のときに、botがそのチャネルに参加していて投稿できることを確かめる。登録・編集の画面では、接続を選ぶとチャットツールからチャネルの一覧（Slackは `conversations.list` の公開チャネル。botが参加していないもの・共有チャネルは理由を出して選べなくする）を取り、名前で絞って選ぶ。一覧に出ないもの（多すぎて途中で読むのをやめた等）・一覧を取れないときのために、IDの入力も残す。一覧から選んでも、保存のときは同じように確かめる。タスクの結果の通知の出口には選べない（対話の出口だけに使う）。
- **タスクの設定**：タスクの版に「対話の出口」を足す（InteractionBindingを別のModelにせず、結果の通知と同じくタスクの版の項目にする。§4.1の `interaction`）。選べるのは、結果の通知の出口と同じく、タスクの範囲に許された対話の出口だけ。スレッドは1つのRunに1つ（`one_per_run`）で、最初の質問のときに作る（`first_question`。質問がなければ完了等の報告のときに作る）。返信のモードは普通の返信（`thread_reply`）だけ。スレッドに出すイベントは、質問・回答の受付と、完了・失敗・停止の報告に決め、設定の項目にしない。対話の出口のあるタスクのRunは答える人がいるRunとして扱い（`ask_user` を出し、ワークスペースを保存する。§7.9）、起動のしかた（入口・手動実行・チャットからの起動）によらない。
- **回答の形**：質問（`ask_user` の1〜3問）は、親メッセージ（タスクの名前とRunの画面へのリンク）のスレッドへ、選択肢のボタンつきで投稿する。1問で単一選択なら、ボタンを押すとその選択で回答を確定する。複数の質問・複数選択では、ボタンで選ぶと選んだ状態をメッセージに表示し、「この内容で回答」のボタンで確定する。スレッドへの普通の返信も回答として受け、ボタンで選んでいた分があればそれに返信の文を補足として添えて、なければ返信の文だけを回答として確定する（モデルが読み取る）。確定したら、質問のメッセージのボタンを消し、回答者の表示名と回答を書いた形に書き換える。ボタンの受信には、Slackのアプリの Interactivity のURLも同じ受け口に設定する。
- **受け口**：`/api/hooks/channels/slack/<接続のID>/` で、Events API（`message` のイベント）とInteractivityの両方を受ける。Signing secretで署名と時刻（5分以内）を確かめ、Events APIのURLの確認（`url_verification`）に答える。受け付けた要求は ChannelMessageReceipt に記録してすぐに200を返し、照合と回答の適用はqclusterで行う（§4.7）。
- **完了の報告**：完了・失敗・停止は、状態、最後の応答（通知の書き方で `prepare_notification` の文章を作っていればその文章）、Runの画面へのリンク（社内の認証が要る。`YORIKI_PUBLIC_URL` から作る）をスレッドへ投稿する。成果物のファイルはSlackへ上げない（Runの画面から取る）。
- **スレッドからの停止**：親メッセージに「停止」のボタンを置く（Runが動いている間だけ。止められるのはチャネルの参加者。authorization.md §5.5）。Slackでは押すと確認のダイアログ（ボタンの `confirm`）を出し、確かめたものだけが届く。受け口で記録し、qclusterで照合（接続・Workspace・チャネル・親メッセージ）してから、Webの停止と同じ共通の経路（`request_cancel`）で停止を依頼する。止めた人はチャットツールのuser IDと表示名で記録し（Runの状態の記録の `external` と理由の文。Yorikiのユーザーには結び付けない）、スレッドに止めた人を知らせる。Runがもう止められない（終わった・停止中）ときは、受け付けないことを本人に知らせる。接続が停止中なら取り込まない（ほかの受信と同じ）。報告を投稿したら、親メッセージを書き換えてボタンを消す。スレッドを作る前（最初の質問より前）はWebのRunの画面からだけ止められる（起動時にスレッドを作る設定は作らない）。
- **後回し**：チャネルの発言から新しいRunを起動すること、起動した本人からの追加指示（YorikiのアカウントとSlackのユーザーの対応付けが要る。authorization.md §5.5）、本人へのDM、起動時にスレッドを作る設定、回答の添付ファイル、Socket Mode、Slack Connectの共有チャネル・非公開チャネル（確かめるのはアプリが参加した公開チャネルだけ）。

**Discord**（`yoriki.channel.discord`）：タスクの設定・回答の形・確定・Webの画面・完了の報告はSlackと同じにし、Discordに合わせて次を変える。

- **接続**：DiscordのBot（アプリ）1つと、サーバー（guild）1つを1つの接続とする（別のサーバーは別の接続にする）。資格情報はBot tokenとPublic Key（ボタンの要求の署名を確かめる鍵）で、サーバーのguild IDと一緒に入力する。作るときと資格情報を変えるときに、Botのユーザー（`/users/@me`）、アプリの設定（`/applications/@me`。Public Keyが合っていること、特権のintent MESSAGE_CONTENTが有効なこと）、Botがそのサーバーに参加していることを確かめ、guild IDと名前、Botのユーザーを保存する。
- **対話の出口**：サーバーのテキストチャネル（種類 `GUILD_TEXT`）だけを登録できる。登録のときに、Botのロールとチャネルの権限の上書きから、チャネルを見る・投稿する・履歴を読む・公開スレッドを作る・スレッドに投稿する、の権限があることを計算して確かめる。画面のチャネルの一覧は、サーバーのテキストチャネルのうち、この権限がそろっているものだけを出す。
- **スレッド**：親メッセージ（タスクの名前とRunの画面へのリンク）をチャネルへ投稿し、そのメッセージから公開スレッドを作る（スレッドのIDは親メッセージのIDと同じなので、それを `thread_ref` にする）。スレッドを作れずに親メッセージだけが残ったときは、次にスレッドへ投稿するときに作り直す（同じメッセージからスレッドは1つしか作れないので、二重にはならない）。アーカイブされたスレッドへは、投稿すれば戻る。親メッセージの投稿の結果が分からないときは、Slackと同じく確認待ちにする。メッセージの本文は利用者・モデルの文のメンションが効かないようにして送る。
- **ボタンの受信**：ボタン（message component）は、DiscordのアプリのInteractions Endpoint URLに設定したHTTPの受け口（`/api/hooks/channels/discord/<接続のID>/`）で受け、Public Key（Ed25519）で署名と時刻を確かめる。受け口は、記録して「受付」（メッセージを変えない遅延の応答）を3秒以内に返す。URLを設定するとDiscordはボタンをGatewayへ送らないので、二重には届かない。ボタンの押下は後から読み直せないので、apiのどの台でも受けられるHTTPで受ける（複数台でもlistenerの引継ぎに左右されない）。
- **返信の受信**：スレッドへの普通の返信は、Gatewayでしか受けられないので、常駐するchannel-listener（§10）がBotとしてGatewayにつないで受ける（intentは GUILDS・GUILD_MESSAGES・MESSAGE_CONTENT）。受けた返信は、受け口と同じく ChannelMessageReceipt に記録し、照合と適用はqclusterで行う（重複のキーはメッセージのID）。listenerがつなぎ直せずに新しいセッションで始めたときは、確認待ちのRunのスレッドを、最後に記録したメッセージの後からRESTで読み直して記録する（短い切断はGatewayのRESUMEで続きから受ける）。
- **停止**：親メッセージの「停止」のボタンを押すと、受け口は押した本人だけに見える確認のメッセージ（「停止する」のボタンつき）をその場で返す（記録しない）。「停止する」を押したものだけを記録し（ボタンに親メッセージのIDを入れる。親メッセージは親チャネルにあるので、照合は親チャネルとそのIDで行う）、確認のメッセージを「受け付けた」形に書き換えて応答する。
- **知らせ**：受け付けなかったボタンには、押した本人だけに見える応答を返す（受け口で受けたinteractionのtokenを使う。tokenは知らせを送ったら記録から消す）。受け付けなかった返信には、本人だけに見える知らせがないので、その人宛ての返信をスレッドに書く。
- **後回し**：Slackと同じもの（チャネルからの起動、追加指示、DM等）に加えて、フォーラムチャネル・お知らせチャネル・非公開スレッド、ボタンもGatewayで受けること。

### 4.7 同一スレッドでの質問・回答とRun再開

スレッドの単位はフロー定義ではなく一回のRunとする。同じ定期タスクの次回実行や同時実行には別スレッドを割り当てる。最初の質問時に指定チャネルへ親メッセージ／スレッドを作り、Run、Conversation、Interaction Binding Revision、外部スレッド参照をExternalThreadBindingとして保存する。必要なフローでは起動時に作成する設定も選べる。再質問やAttempt変更で作り直さない。

```mermaid
sequenceDiagram
  participant R as Runner
  participant C as 共通基盤
  participant P as Channel Plugin
  participant H as チャネルのスレッド
  R->>C: 質問・Checkpointを保存
  C->>C: WAITING_USERと質問Outboxを確定
  C->>P: 既存スレッド取得／初回作成
  P->>H: 質問を投稿
  Note over R,C: 待機中はWorkerを解放
  H->>P: 同じスレッドに返信
  P->>C: 認証済みConversationInput
  C->>C: 回答保存・同じRunを再キュー
  C->>R: 新しいAttemptでCheckpointを復元
  loop 必要な追加確認
    R->>C: 次の質問
    C->>P: 同じスレッドへ配信
    P->>H: 質問・回答受付を表示
    H->>P: 返信
    P->>C: 同じRunへの回答
    C->>R: 続行
  end
  R->>C: 業務結果と完了を確定
  C->>P: 完了報告
  P->>H: 同じスレッドに結果を表示
```

質問はClarificationRequestとしてID、世代、本文、回答形式、期限を持つ。ジョブが動いていなければ、snapshotを保存・検証した後、質問、WAITING_USER、Checkpoint、質問配信Outboxを同じDB transactionで確定する。ジョブが動いていれば、snapshotとCheckpointは作らず、同じAttemptのまま質問、WAITING_USER、質問配信Outboxを確定する（§5.3）。上の図はジョブが動いていない場合を示す。質問の文面や選択肢はエージェントが作れるが、未保存状態で外部へ質問したり、通知の書き方で質問ID・回答条件を変更したりしない。質問投稿に失敗した場合も回答待ちの状態を保持し、配信だけを再試行する。

最初のスレッド作成はRun単位で直列化し、以後の投稿は作成結果が確定してから送る。親投稿に成功した直後の障害では、operation key・外部message参照・提供側で可能な照合を使う。結果不明のまま親投稿を無条件に再作成しない。先に届いた返信は受信記録として保持し、スレッド対応の確定後に照合する。確実な照合ができない場合は運用上の復旧待ちとし、同じRunへ複数の有効スレッドを割り当てない。

返信はprovider、接続インスタンス、tenant／Workspace／guild、channel、threadの組で対象を特定する。名前、本文のrun_id、返信者が指定したcallbackだけで対応付けない。ConversationInputには外部event／message ID、送信者ID、本文、添付参照、返信対象、発生時刻を記録する。受信を永続化してprovider所定の応答を返し、LLM処理やRun再開をHTTP受付の中で待たない。

指定チャネルに参加している人なら誰でも、そのスレッドから回答・停止を行える。人のいない起動（入口）で始まったタスクのRunは指示を受け取らないので（authorization.md §6）、追加指示は受け付けない。回答は、エージェントが尋ねた質問への答えとしてだけ取り込み、実行許可（使えるConnector・Tool・出口）は変わらない。個別の回答者登録、担当者の割当、Yorikiアカウントの作成や外部アカウントとの紐付けは必須にしない。対応者の範囲はチャットツール側のチャネルアクセス管理に任せ、Yorikiには別の回答者ACLを作らない。スレッドはチャネル参加者が参加・返信できる種類で作成し、別途招待が必要な限定スレッドを既定にしない。

基盤は提供側の認証を検証した人間のメッセージであり、設定済み接続・チャネル・スレッドから届いたことを確認して受け付ける。回答者はproviderのユーザーID・表示名で履歴に残し、Runの実行許可（タスクの範囲）と区別する。フローに元から設定されたTool・資料・予算の範囲で処理し、返信した人によって実行権限が拡大する仕組みにはしない。チャネル選択時に、質問・結果を参加者が閲覧してよいことを設定者が確認できる表示にする。

初期仕様では一Runにつき未回答の質問は一つとする。普通の返信は受付時の未回答質問の世代へ結び付ける。質問番号や返信対象が指定されていればそれを優先し、解決済みの質問への遅延返信を後続質問の回答へ転用しない。世代切替の競合や回答対象が曖昧な場合は同じスレッドで確認する。複数人の同時回答やWeb画面との競合はrevision検証で一度だけ確定し、余分な回答を黙って上書きしない。

有効な回答候補、ConversationMessage、質問状態、再開Outboxを原子的に保存し、Attemptを手放していれば同じRunをWAITING_USERからQUEUEDへ戻し、次のAttemptが元のManifestとCheckpointを復元して回答を反映する。手放していなければ同じAttemptへ回答を渡す。不足があれば同じスレッドで再質問する。追加添付は管理側が取得・検証してArtifactとして保存できてから反映する。取得できないファイルは未取得として示し、入力が揃ったことにしない。

実行中の返信は、人が起動したRunで、送り主がそのRunを起動した本人（Yorikiのアカウントに紐付いた人）のときだけUserInstructionとして次の安全な区切りで取り込む（ほかの参加者の指示を、起動した人の権限で実行しないため）。それ以外の参加者の返信と、入口から起動したRunでは、未回答の質問への回答としてだけ受け付け、それ以外の返信は取り込まずに、受け付けないことをスレッドで知らせる（authorization.md §6）。停止は共通取消経路へ渡す。挨拶・雑談・別依頼で現在の質問を自動解決しない。Bot自身や他Botの投稿、連携による反射イベントは回答入力から除外し、外部event IDとmessage IDで再送を重複適用しない。既に適用した回答の編集・削除では過去の判断を巻き戻さず、訂正は、起動した本人からなら新しい指示として受け付ける（それ以外は、未回答の質問への回答のときだけ受け付ける）。

スレッドには質問、回答受付、実際の再開、必要な節目の進捗、完了・失敗・停止を出す。回答の受付と適用完了を区別し、tokenやToolログを逐次転送しない。Webチャットも同じConversationを表示し、外部からの回答と適用結果を確認できる。対話スレッドでのやり取りをZapier等の結果通知先へ逐次送ることはしない。

**初期の実装（Slack。Discordも同じ）**：

- **送信**：親メッセージ・質問・完了等の報告は、今の配信（Delivery）に載せ、再試行・確認待ち・手での送り直しも同じに扱う。質問は確認（ClarificationRequest）を作ったRunEventごとの別のイベント（`run.waiting_user`）として配信する（配信のキーは今の「RunEvent・出口の版」のまま）。スレッドの作成はRunごとにExternalThreadBindingの行をロックして直列にし、親メッセージの投稿の結果（channel IDと `ts`）を保存してから、そのスレッドへ投稿する。親メッセージの投稿の結果が分からない場合（送った後に応答が失われた等）は、自動で作り直さず確認待ちにする（Slackには重複のキーがないため。§4.5）。人がチャネルを確かめて配信を送り直したら、作り直してよいことにする。Runが終わったら、答えられないまま残った質問のボタンを閉じる。送る直前に、出口が有効で範囲の中にあるか、機密の結果を送ってよいかを確かめ直す（authorization.md §5.5）。
- **照合**：受信は、接続、Workspaceのteam ID、channel ID、スレッドの親の `ts` の組で ExternalThreadBinding を引き、どれかが合わなければ業務の入力にしない（記録だけ残す）。bot自身の投稿・ほかのbotの投稿・編集・削除・スレッドの外の発言は取り込まない。本文のない返信（ファイルだけの共有等）は回答にせず、受け付けないことを知らせる（回答の添付ファイルは後で）。同じイベント（Events APIの `event_id`、Interactivityの `action_ts` とメッセージ）は1回だけ適用する。
- **確定**：回答は、Runが確認待ちで、その確認が回答待ちのときだけ、確認の世代（ボタンに埋め込んだ確認のID。普通の返信では受信の時点で回答待ちの確認）に対して1回だけ確定する（ClarificationRequest の行のロック）。回答者はSlackのuser IDと表示名で記録し、Yorikiのユーザーには結び付けない（`answered_by` は空。権限は増えない）。確定の後に届いた回答、回答待ちの確認がないときの返信、解決済みの確認のボタンは適用せず、受け付けないことをスレッドに返す（人がいる起動でも、追加指示は後回しなので同じ）。返信が答えになっているかをサーバーでは判定せず、回答待ちの確認があれば回答として確定する。答えになっていなければ、モデルがもう一度尋ねる（上の「挨拶・雑談で現在の質問を自動解決しない」は、この尋ね直しで満たす）。
- **尋ねること**：対話の出口のあるタスクのRunでチャネルの参加者に尋ねるのは、業務の質問（`ask_user`）だけにする。Skill・タスクの編集の確認は出さず、プロバイダの障害でのモデルの切り替えも尋ねずに失敗にする（ほかのタスクと同じ。失敗はスレッドへ報告する。harness.md §10.8）。
- **Webの画面**：対話の出口のあるタスクのRunでは、タスクのRunの画面にも会話の画面と同じ回答の欄（選択肢と自由文）を出し、Webからも回答できる。答えられるのは、そのRunの作業の記録を見られる人（タスクを管理できる人）と、手動実行・チャットから起動した本人（チャットから起動した本人には、結果に加えて質問と回答の欄を見せる）。どちらもタスクの範囲の中の人で、回答してもRunの権限は増えない。Slackとの競合は、上の確定と同じく確認ごとに1回だけ確定し、先に届いたほうを採る（後から届いたものは、Slackならスレッドで、Webならエラーで回答済みと返す）。Webで確定したら、Slackの質問のメッセージのボタンを消し、Yorikiのユーザーの表示名でWebから回答したことと回答を書いた形に書き換える。Webの回答は `answered_by` にYorikiのユーザーを入れる。停止は、Runの画面（今までどおり）とスレッドの親メッセージのボタン（§4.6）のどちらからもできる。
- **Runの画面のスレッド**：タスクのRunの画面に、対話の出口の名前、チャネルの名前、スレッドの状態（作成前・作成済み・確認待ち）とスレッドへのリンクを出す。見せるのは、Webから回答できる人と同じ（作業の記録を見られる人と、手動実行・チャットから起動した本人）。リンクはスレッドを作ったときにAdapterから得て ExternalThreadBinding に保存する（Slackは `chat.getPermalink`、Discordはサーバー・スレッドのIDから組み立てる）。得られなければリンクなしで出す（スレッドは作れているので失敗にしない）。スレッドを作る前は、最初の質問（質問がなければ完了等の報告）のときに作ることを示す。

完了までのWAITING_USER、QUEUED、RUNNING、RETRY_WAITをまたいで同じスレッドを維持する。外部スレッドのアーカイブはRun完了を意味しない。Discord等で再開操作が必要なら権限の範囲で同じthreadを復帰させる。削除・権限失効・Bot停止等で使えない場合は新しい公開チャネルへ自動転送せず、Web画面で未配信と復旧方法を示す。返信受信経路の切断時は再接続・受信位置の復元と取得可能な範囲での照合を行い、回収できない欠落は明示する。

確認待ちの間はワークスペースの保存期限（§8）で消さないので、回答期限まで復元可能な状態を保持する。期限超過や復元不可なら勝手に最初から実行せず、FAILEDとして終了する。再開可能なCheckpointが残っていれば、その旨と「続行」の操作を表示する。Run終了時にExternalThreadBindingを終了扱いにし、最後の配信が未達なら配信だけは継続できる。終了後の返信で完了Runを復活させない。明示的な続行依頼は権限と予算を再確認した新しいRun・スレッドへ引き継ぎ、元の履歴へのリンクを残す。

### 4.8 LLMプロバイダとモデルの選択

エージェントが使うLLMは、管理画面で登録したプロバイダ接続とモデル設定から選ぶ。特定のLLM APIに依存しないよう、LLM経路の内側にProvider Adapterを置き、各社の応答形式・Tool呼出し・利用量を共通の形に変換する。

| 種別 | 接続方法 | 主な用途 |
|---|---|---|
| OpenAI | 公式API | 汎用 |
| Anthropic（Claude） | 公式API | 汎用 |
| Google（Gemini） | 公式API | 汎用 |
| ローカルLLM | セルフホストのサーバー。base URLを指定し、OpenAI互換のAPIで呼ぶ（vLLM、Ollama、LM Studio、llama.cpp server等） | 個人情報や機密情報を扱う業務（推奨）、検証、費用の抑制 |

種別の違いは、クラウドサービス（OpenAI・Anthropic・Gemini）かセルフホスト（ローカルLLM）かだけである。どの種別も、接続先ごとに複数の接続を登録できる。

- **プロバイダ接続（LLMConnection）**：種別、API key（DBに暗号化して保存）、base URL（ローカルLLMのみ）、timeout、同時実行数・rate limitを持つ。permissionを持つ人（既定では基盤管理者）だけが登録・変更できる。API keyはSandboxへ渡さず、ログ・画面へも出さない。MVPではProvider AdapterをControl Planeのプロセス（apiと、Runnerが動くqcluster。同じイメージ）の中で動かす。QClusterだけのWorkerサーバー（§6.1）のRunnerも、HTTPを介さず同じプロセスの中のProvider Adapterを通してLLMを呼ぶ（モデルのAPIへ直接接続しない）。API keyを読めるのはControl Planeと同じ信頼範囲のサーバーだけにし、SandboxとLLMへは渡さない。API keyは管理画面で接続と一緒に登録し、DBに暗号化して保存する（鍵はDBに置かず環境変数で渡す。deployment.md §5）。API keyは書き込み専用で、画面とAPIには末尾の4文字だけを出す。接続の種別とbase URLは、作成した後は変えられない。接続先ごとに接続を作り（複数を登録できる）、API keyはいつでも差し替えられる。接続先を後から変えられると、登録済みのAPI keyが別のサーバーへ送られたり、モデル設定の版の呼出し先が後から変わったりするため。接続先を変えるときは新しい接続を作り、モデル設定の新しい版でそれを選ぶ。クラウドサービス（OpenAI・Anthropic・Gemini）の接続先は固定し、base URLを指定できるのはローカルLLMだけにする。Connector・外部連携の資格情報も同じ方式で保存する（§4.9）。
- **接続の上限**：同時実行数（既定は4）と1分あたりの要求数（既定は上限なし）を、接続ごとに全Workerを通して数える。接続の行をロックし、期限付きの枠（LLMConnectionLease）を数えてから呼び出す。親・サブエージェント・圧縮・評価の判定の呼出しをすべて数え、管理画面の接続の確認は数えない。要求数は直近60秒に始めた要求の数で、失敗した要求と再試行も1回に数える。空かなければ10分まで待ち、それでも空かなければプロバイダの障害として扱う（harness.md §10.8）。上限を変えると、実行中のRunにも次の呼出しから効く。待つ順番は保証しない。
- **モデル設定（ModelProfile）**：接続、モデル名、最大入力・出力token、入出力の単価（100万tokenあたりの米ドル）、対応能力（Tool呼出し、画像入力、構造化出力、prompt caching、推論の制御）を版付きで持つ。単価はUsageLedgerの金額計算に使い、ローカルLLMは0または設定した原価とする。管理画面とAPIでは1つの設定として見え、中身を変えて保存するとサーバーが新しい版を作る（編集を始めた時点の版番号を送り、その間に別の版ができていれば競合として断る）。版の履歴は読み取り専用で見られる。
- **effort（推論の量）**：推論の制御に対応したモデル設定は、そのモデルが受け付けるeffortの値（各社の指定そのまま。例：OpenAIの `reasoning_effort`、Anthropicのeffortやthinkingの予算、Geminiのthinkingの予算）と既定の値を持つ。Yoriki独自の段階には読み替えず、Provider Adapterはモデル設定の値をそのまま各社のAPIへ渡す。推論のtokenは出力の単価で計算し、UsageLedgerに分けて記録する。予算の予約では、最大出力tokenに推論の分を含めて見積もる。
- **会話とタスクでの選択**：利用者が、会話の開始時にモデル設定を直接選ぶ（基盤管理者が既定のモデル設定を決める）。タスクはTask Definitionで選ぶ。effortは、選んだモデルの既定の値から始まり、利用者が固定することも、自動に任せることもできる。個人情報や機密情報を扱う会話・タスク（機密のConnector・Skillを使えるのはこれだけ）では、ローカルLLMのモデル設定だけを選べる（§4冒頭）。どのモデル設定をどの部門・タスクに使わせるかも設定できる。Run受付時に使うモデル設定の版を固定し、実行中に管理画面でモデル設定を変えても進行中のRunは切り替えない。
- **自動の切り替えはeffortだけ**：Runnerは、選んだモデルの中で、そのモデルが受け付けるeffortの範囲で上げ下げしてよい（例：同じ失敗が続いたら上げる、要約・整形のような軽い手順は下げる、予算の残りが少なければ下げる）。規則は設定で決め、最初の実装は利用者の明示とSkillの指定だけとし、自動の規則は実際の利用量と費用を見てから決める（データの形は最初から自動にも耐えるようにする）。利用者がeffortを固定した会話・タスクでは自動で変えない。モデル設定（送り先とモデル）は自動では変えない。
- **モデルの切り替えは利用者が明示したときだけ**：会話の途中で、利用者が別のモデル設定やeffortを指定できる（「高性能なモデルで考え直して」「ここからは軽いモデルでいい」、画面の操作）。会話の履歴とTool結果はProvider Adapterの共通の形で引き継ぐが、推論の途中経過（プロバイダ固有）は持ち越さず、prompt cachingの効果もなくなる。
- **障害のとき**：接続障害・timeout・rate limit・再試行できる5xxでは、Runnerが同じモデルで間をおいて再試行する。それでもつながらなければ、別のモデルへ自動では切り替えない。会話では、利用者に「このモデルにつながりません。別のモデルで続けますか」と確認を求めて回答を待つ（WAITING_USER。候補は、下の条件を満たすモデル設定と「同じモデルでもう一度試す」。候補のモデルがなければ「もう一度試しますか」と尋ねる）。利用者が選べば、そのモデルで続ける。タスクではRunを失敗とし、タスクの通知設定でエラーを通知する（修正チャットのタスクのRunは会話と同じく確認で待つ。§11.11）。入力が長すぎる等、指示の内容による失敗では再試行もしない。
- **切り替えにかける条件**：利用者がモデルを切り替えるときも、Runnerがeffortを変えるときも、切り替える前に確かめる。個人情報や機密情報を扱う会話・タスク（機密のConnectorは、これらでだけ使える）ではローカルLLMのモデル設定だけ、Skillが必要とする能力（Manifestに追記したSkillを含む）を持つモデルだけ、その会話・タスク・部門に許したモデル設定だけにする。予算は切り替えた先の単価で予約と残額の確認をやり直す。切り替えるたびに、きっかけ（利用者・自動の規則）と元・先のモデル設定の版・effortをRunEventに記録し、Manifestへ追記する（Skillの版の追記と同じ。§3.2）。料金はUsageLedgerに、実際に使ったモデル設定の版の単価で記録する。
- **能力の検証**：Skillが必要とする能力（Tool呼出し、画像入力、推論の制御等）を、使うモデルが持つかを、Task Definitionの保存時と、Run開始時・モデルの切り替え時（会話でSkillを指定したとき、エージェントがSkillを読み込むときを含む）に確かめ、満たさない組合せでは使わない。エージェントには、使うモデルで使えないSkillを候補として見せない。ローカルLLMでTool呼出しが不安定なモデルは、Tool呼出し不可として登録する。

Provider Adapterは、メッセージ・Tool定義・オプションを受け取り、テキストの差分、Tool呼出し、利用量、プロバイダの要求IDを共通のイベントとして返す。プロバイダ固有の機能（prompt caching等）は能力として宣言し、Runnerは能力がある場合だけ使う。実装は各社のAPIクライアント（`openai`・`anthropic`・`google-genai`）を直接使い、ローカルLLMはOpenAI互換のAPIとして `openai` クライアントで呼ぶ。SDKの自動再試行は切り、再試行とeffortの調整はRunnerが判断する。

エージェントの実行ループ（Tool呼出し→実行→再送）には、各社のAgent SDK（OpenAI Agents SDK、Claude Agent SDK、Google ADK）や各社のCLI製品を使わず、Provider Adapterの上にYoriki自身のRunner（ハーネス）を置く。理由は、実行状態の正本をPostgreSQLに置く設計（§5・§6）、停止・回答待ち・再開と予算の制御、モデルの差し替えとeffortの調整、Sandboxに通信とSecretを持ち込まない原則（§7）を、SDKの流儀に縛られずに保つため。ハーネスは、公開されているコーディングエージェントの実装（Codex CLI、Gemini CLI、OpenCode、DeepSeek Harness、OpenHands、SWE-agent等）を読んで設計思想を学んだうえで、業務ツールとしてYoriki独自に設計する（[harness.md](harness.md)）。土台はコーディングエージェント（ファイルの読み書き・編集・検索、呼出しごとのコマンドの実行とバックグラウンドのジョブ、長い出力の退避、文脈の圧縮、エラーをモデルに返して直させる周回）で、その上にSkill・Connector・成果物・確認待ち・予算・権限などの業務の層を載せる。

### 4.9 外部データへの接続（Connector Plugin）

社内DB、SharePoint、Google Drive等の外部データは、Zapierへの投稿と同じく、Control Planeが仲介して接続する。Sandboxから直接接続させない。SandboxはLLMが生成したコードを実行する場所なので、接続情報を渡すと、コードから読み出されたり、許可していない操作に使われたりするため。

#### 4.9.1 共通の仕組み

| 項目 | 内容 |
|---|---|
| 登録 | Connector管理者（permissionを持つ人）が管理画面で、接続とConnectorを登録する。接続は、種類ごとに項目の違う接続先（DBの種別・ホスト・DB名、HTTPのホスト等）、認証方式、資格情報（パスワード・token等。DBに暗号化して保存する。§4.8）を持つ。Connectorは、1つの接続の上で、公開する範囲（表・ビュー、サイト・フォルダ等）、上限、機密のフラグを版付きで持つ。1つの接続の上に、範囲と使える人の違うConnectorを複数作れる（例：同じ販売管理DBの上に、経理部向けの「取引先マスタ」と営業部向けの「受注実績」） |
| 操作 | Connectorは提供する操作を、読取り（`read`）と書込み（`write`）に分類して宣言する。例：`sharepoint_search`（read）、`sharepoint_download`（read）、`sharepoint_upload`（write） |
| 利用の許可 | 所属とpermissionの2軸で判定する（[authorization.md](authorization.md) §5.2）。Connectorは範囲（個人・部門・全社・システム）を持つ。部門のConnectorは1つの部門に属し、使える部門の人が会話で使える（表の名前と説明を見て、操作する。列の説明の読み取りは `datasource_describe` で行う。管理画面の試し実行と接続先の表の一覧は編集の権限。authorization.md §5.2）。全社のConnectorは全員が使える。システムのConnectorはシステムタスクだけが使い、会話には出さない。個人のConnectorは本人のOAuthのtokenで動き、本人だけが使う（§4.9.7）。部門・全社・システムのConnectorの作成・編集・削除は、Connector管理者（`connector.add_connector`・`change_connector`・`delete_connector`）が所属を問わず行う。使える範囲を変えると、実行中のRunにも次の操作から効く。エージェントは、会話では利用者がアクセスできるConnector、タスクではタスクの範囲でアクセスできるConnectorから探して使う（定義で選んだものは使うよう指示するもの）。既定は読取りの操作だけとし、書込みは今は持たない（入れるときは出口として扱い、タスクに許された書込み先だけにする） |
| 機密のフラグ | 個人情報を主な中身とする接続先には、Connector管理者が機密のフラグ（境界の版の項目）を付ける。フラグの付いたConnectorは、機密の会話・タスク（§4冒頭）でだけ一覧に出し、使わせる（機密の会話はローカルLLMのモデルだけで、扱わない会話に戻せないので、クラウドのモデルへは渡らない。harness.md §10.2）。一部の列だけが個人情報の場合は、フラグではなく公開する範囲で外す |
| Skillからの利用 | Skillは、使うConnectorと、その操作（例：`datasource_describe`・`datasource_query`、`sharepoint_download`）と対象（社内DBでは使う表。省けばそのConnectorの公開する表のどれでも）を要件として宣言できる（宣言しなくてもよく、その場合はエージェントがRunの範囲で使えるConnectorから探して使う。1つのSkillが宣言できるConnectorは5つまで、1つのConnectorで宣言できる表は100まで）。宣言は使用の指示で、Runのアクセス範囲に関わらない。社員やエージェントがチャットでSkillを作るときも同じ。宣言はSkillの中身なので、Skillの範囲の全員に見えるConnectorだけを宣言して公開できる（個人のSkillは本人が使えるもの、部門のSkillはその部門と全社、全社のSkillは全社、システムのSkillはシステム・全部門・全社。切戻しも同じ。authorization.md §5.1）。これにより、選べるSkillの宣言はそのセッションで使える。公開していない表を挙げている等の気になる点は画面で知らせるだけで、公開を止めない。使えるかと、表と操作の境界は、操作のたびにセッションの権限とConnectorのその時点の版で強制する |
| 結果 | ファイルや大量の結果はArtifactとして保存し、Sandboxの `/workspace/input/connectors/{invocation_id}/` へ読取り専用で展開する（§7.1）。LLMには件数・ファイル名・先頭部分などの要約だけを返す |
| 記録 | 操作、引数、対象、件数・サイズ、所要時間、Connectorの版をToolInvocationに記録する |

Connectorは「接続」「境界」「使い方」の3層に分けて管理する。

| 層 | 中身 | 変更できる人 |
|---|---|---|
| 接続 | 接続先、認証方式、Secret、接続の上限（同時実行数等）。版は持たず、変えると実行中のRunにも次の操作から効く。接続先を変えるときは資格情報を入れ直す（登録済みの資格情報を別の接続先へ送らないため）。種別（DBの種類等）は変えない。エージェントには見せない | permission（`connector.view_databaseconnection`・`add_`・`change_`・`delete_`。変更できる人は閲覧もできる）を持つ人。所属は問わない |
| 境界（Connector） | 使う接続、公開する表・ビュー・サイト・フォルダ・APIの操作、許可する操作（読取り・書込み）、上限、機密のフラグ（版付き。使う接続は作成後は変えない）。範囲と部門（版に入れない） | Connector管理者（permission。所属は問わない） |
| 使い方（Skill） | 表・列の意味の説明（データ辞書）、SQLのひな形、突合のルール、フォルダの構成、取込み形式への項目の対応表、Connectorを呼ぶスクリプト | Skillと同じ。チャットでエージェントに直させ、Draft → 評価 → 公開（§3.5〜§3.7） |

試行錯誤で調整するものは「使い方」に置き、Skillとして版を管理する。境界の範囲内の調整は、Skillの権限の範囲で公開できる。境界を広げる必要がある場合は、エージェントがConnector管理者への依頼を作る。Connectorの実装（Adapterのコード）は開発者がリポジトリで追加し、基盤管理者がPluginとして導入する。

書込みの操作は外部への確定した変更なので、Runの停止で巻き戻さない（§5.3）。実行した内容を結果に示し、必要な取消しは該当する操作として行う。Runの成果物を決まった場所へ保存するだけなら、書込みの操作ではなく、Destination（配信、§4.4）として設定する。

認証は、用途によって次のどちらかにする。

- **資格情報はConnectorの範囲で決まる**（authorization.md §5.2）。起動のしかたでは変えない。
- **利用者の権限で接続する（個人のConnector）**：本人が業務画面で接続したときに同意を得たOAuthのtoken（Microsoft Graph、Google Drive）で接続し、その利用者が見られる範囲だけを扱う。本人だけが使い、会話と本人の個人のタスクで使う。tokenはControl Planeで暗号化して保持する（§4.9.7）。
- **アプリの権限で接続する（部門・全社・システムのConnector）**：会話でもタスクでも、Connector管理者がアプリとして登録した共有の資格情報を使う。権限は対象のサイト・フォルダに限定する（例：Microsoft Graphの `Sites.Selected`）。Google Workspaceのドメイン全体の委任のような広い権限は使わない。

#### 4.9.2 社内DB（データソース）

社内DBは、SQLで読取りだけを行うConnectorとして扱う。エージェントには `datasource_describe`（公開している表・列の説明）と `datasource_query`（SELECT文と引数）を渡し、結果はCSVのArtifactとして保存して `/workspace/input/connectors/{invocation_id}/` へ置く（§7.1）。初期の種別はPostgreSQL、MySQL、SQL Serverとする。

書込みの禁止は、次のように複数の層で強制する。LLMへの指示やSkillの記述には頼らない。

1. **DBのアカウント**：SELECT権限だけを持つ専用アカウントを使う（可能なら読取り用のレプリカへ接続する）。これを第一の防御とする。
2. **接続**：読取り専用のtransactionで実行する（PostgreSQLの `default_transaction_read_only`、MySQLの `READ ONLY` transaction、SQL Serverの `ApplicationIntent=ReadOnly` と `db_datareader`）。
3. **問い合わせの検査**：SQLを構文解析し、1つのSELECT文だけを受け付ける。複数文、DDL・DML、ファイルや外部への出力を伴う関数は拒否する。
4. **範囲と上限**：管理者が公開したスキーマ・ビューだけを対象にし、実行時間、行数、結果のサイズに上限を設ける。個人情報を含む列は、ビューで除いて公開する。

初期に用意するConnectorは、SQL Server・PostgreSQL・MySQLの3種類とする。

| 種別 | ドライバ | 実行時間の上限 | 注意点 |
|---|---|---|---|
| SQL Server | pyodbc＋Microsoft ODBC Driver 18 | 問い合わせのtimeoutと `SET LOCK_TIMEOUT` | 業務DBに読取りの問い合わせを流すと、更新処理をロックで待たせることがある。読取り用のレプリカ（Always Onの読取り専用レプリカ等）か、DB側でSNAPSHOT分離が有効ならそれを使う。ODBC DriverはMicrosoftのライセンスのため、リポジトリには含めず、本体イメージのビルド時にMicrosoftのリポジトリから取得する（ビルドする人がライセンスに同意する）。本体イメージは公開しない（§10.1） |
| PostgreSQL | psycopg 3 | `statement_timeout` | 読取り専用のtransactionで実行する |
| MySQL | PyMySQL | `MAX_EXECUTION_TIME` | 読取り専用のtransaction（`START TRANSACTION READ ONLY`）で実行する。PyMySQLはPythonだけで書かれたMITのドライバで、クライアントライブラリのビルドが要らない |

- SQLの検査（上の3）は、sqlglotで各DBの方言（`tsql`、`postgres`、`mysql`）として構文解析して行う。文の中のすべての表が、同じ文のCTEか公開した表・ビューであること（スコープごとに解決する）、書込み・`SELECT INTO`・ロックを取る読取り・表のヒント・表を返す関数・別のDBやサーバーの表がないこと、ファイルの入出力や文字列のSQLを実行する関数（`pg_read_file`、`query_to_xml`、`LOAD_FILE`、`OPENROWSET` 等）を使っていないことを確かめる。実行するSQLは、検査した構文木から作り直したもの（コメントを外す）にし、検査したものと実行するものを食い違わせない。引数の場所は、どの種別でも `?` で書く。
- 表の名前にスキーマを書かなければ、Connectorの既定のスキーマ（PostgreSQLは `public`、SQL Serverは `dbo`）として検査する。実行するSQLでは、その表の名前に検査したスキーマを付ける（DBが別のスキーマで解決しないようにするため。SQL Serverの `dbo`、PostgreSQLの `pg_catalog` への読み替え）。MySQLはDB名がスキーマで、別のDBの表は使えない。表の名前は、PostgreSQLでは引用符のない名前を小文字として、MySQL・SQL Serverでは書いたとおりに、公開した名前（DBから読んだ実際の名前）と比べる（大文字・小文字を区別するかがDBの設定で変わるため、区別する設定で別の表を通さない）。
- 結果は、サーバー側のcursor（MySQLはバッファしないcursor）で少しずつ取り出し、行数・サイズの上限で打ち切る（残りの行は読まない）。
- `datasource_describe` は、公開しているビュー・表の列名・型と、管理者が付けた説明を返す。列の意味の詳しい説明やSQLのひな形は、SkillのResource（データ辞書）に置く（§4.9.1の「使い方」）。
- 3種類とも同じAdapterの基底クラス（`connector/adapters/base.py`。`check`・`list_tables`・`describe`・`check_query`・`query`）で実装し、種別ごとの違いはドライバ、読取り専用の設定、実行時間の上限、SQLの方言だけに閉じ込める。

#### 4.9.3 SharePoint等のファイル・SaaS

SharePoint・OneDrive（Microsoft Graph）、Google Driveは、検索、一覧、ダウンロードの読取りの操作を持つConnectorとして実装する（まず個人のConnectorとして作る。§4.9.7。アップロード等の書込みは、出口としての許可を設計する将来の段階で足す。authorization.md §7）。ダウンロードしたファイルはArtifactとして保存し、版とhashを記録して、どの時点の原本を使ったかを後から確認できるようにする。

社内システムのREST APIは、APIごとにAdapterのコードを書かず、汎用のHTTP Connectorの設定で追加できるようにする。基盤管理者が、接続先のURL、認証（資格情報は暗号化して保存）、呼んでよい操作（メソッドとパスのパターン、読取り・書込みの分類、入出力の説明）を登録する。書込みの分類の操作は、書込みを出口として許可する将来の段階まで登録できないようにする（authorization.md §7）。登録していないパスやホストへは送信しない。

外部サービスが公式のMCP（Model Context Protocol）サーバーを提供している場合は、MCPサーバーに接続するConnectorとして取り込める。この場合もMCPサーバーへの接続はControl Planeだけが行い、許可したtoolだけをエージェントへ見せる。MCPのtoolも読取り・書込みに分類し、分類できないtoolは書込みとして扱う。

Webの検索と取得も、初期段階の後にConnector（Web検索・Web取得）として加える（MVPには入れない）。任意のURLの取得や検索の文字列は、社内のデータを外へ持ち出す口にも、私設ネットワークの中への要求（SSRF）にもなるため、基盤管理者が有効にしたときだけ、使える範囲を限って使えるようにする。取得は名前解決した公開のIPアドレスに限って接続し、許可したドメインだけに絞る設定も持つ。機密の会話・タスクのRunでは使わせない。検索の先（検索API）は差し替えられるようにする。各社のLLMに組み込みのWeb検索（検索はプロバイダの中で行われ、Yorikiからは通信しない）は、既定では使わず、基盤管理者がモデル設定ごとに許可し、使える部門を限ったときだけ使えるようにする。ローカルLLMにはないため、機密の会話・タスクのRunでは使えない（harness.md §7.4）。

#### 4.9.4 Adapterの契約

ConnectorのAdapterは `validate_config`、`describe`（提供する操作と入出力のSchema）、`execute`（操作の実行）を実装し、他のPluginと同じRegistryで管理する（§3.11。初期の実装は社内DBの基底クラスで、DB接続はextension_id（`yoriki.connector.postgresql` 等）でAdapterを指す。§4.9.2）。接続のSecretとtokenはControl Planeの中だけで使い、Runner・Sandbox・ログへ出さない。QClusterだけのWorkerサーバー（§6.1）のRunnerも、社内DB・SaaSへ直接接続せず、Connector（同じプロセス内のConnectorの処理）を通す。HTTPを介さないだけで、操作のたびの利用の許可の確認（そのRunの実行許可と、その時点の所属・範囲。authorization.md §6）、利用者の権限のtoken、読取り専用の多層の強制（§4.9.2）、行数・サイズ・時間の上限、ToolInvocationへの記録はすべてこの処理の中で行う。接続情報はControl Planeと同じ信頼範囲のサーバーの中だけで使い、SandboxとLLMへは渡さない。

#### 4.9.5 Connectorが動く場所

Connectorは独立したサービスではなく、`yoriki-api` のイメージに含まれるPythonのコード（Adapter）である。登録内容（接続・Connectorの版）と暗号化した資格情報はDBにあり、操作は、それを呼んだプロセスの中で実行される。

| 呼び出し元 | 動く場所 |
|---|---|
| エージェントのTool（`datasource_query` 等） | そのRunを実行しているWorkerのqclusterのプロセス |
| 管理画面での接続確認・スキーマの表示 | apiのプロセス |

このため、Workerを増やすとConnectorを実行する場所も増える。次の点に注意する。

- **接続先への到達**：すべてのWorkerサーバー（とapiのサーバー）から、社内DB・SharePoint等へ接続できるようにする（ファイアウォールの許可）。
- **接続数**：Workerの台数と実行枠の分だけ、社内DBへの接続が増える。接続ごとに同時実行数の上限を持ち（同じ接続の上のConnectorを合わせて数える）、DBで全Workerを通して数える（接続の行をロックして枠の行（ConnectionLease。期限付き）を数える）。社内DBへの接続は操作ごとに開いて閉じ、プロセスで長く持ち続けない。
- **OAuthのtokenの更新**：利用者のtokenのrefreshは、行ロックを取ってから1つのWorkerだけが行う（§4.9.7）。Microsoft等はrefresh tokenを使うたびに新しいものに替えるため、複数のWorkerが同時に更新すると片方が無効になる。
- **MCPサーバー**：HTTPで接続するMCPサーバーを使う。Workerごとにプロセスを起動するstdio形式のMCPサーバーは、初期には使わない。

接続を1か所に集めたくなった場合（社内DBへの接続元を1つに絞りたい、接続数を減らしたい等）は、Connectorだけを実行する専用のqclusterのクラスタを作り、そのサーバーからだけ接続させる方法をとる。初期には行わない。

#### 4.9.6 Skillのスクリプトからの呼出し

Connectorは、LLMのTool呼出しだけでなく、SkillのPythonスクリプトからも呼べるようにする（例：請求書の明細の各行について社内DBを照会して突合する）。Sandboxにはネットワークを与えないまま、次の仕組みで仲介する。

- Sandboxのイメージに、小さなPythonのライブラリ（`yoriki_connector`）を入れる。スクリプトは `yoriki_connector.query("販売DB", sql, params)` のように呼ぶ（`describe` で表と列も読める）。
- 通信路は、Runnerが `docker exec` でSandboxの中に始める中継（補助コマンドの `relay`）だけにする。ライブラリはSandboxの中のUnixドメインソケット（`/tmp` の下）へ要求を送り、中継がexecの標準入出力でRunnerへ渡し、応答を返す。ホストのソケットをmountしない（gVisorでホストのソケットへの接続を許す設定が要らず、手元のDocker Desktopでも同じに動く。Sandboxからの通信はRunnerが始めたexecを通るものだけで、外へは出ない）。中継はAttemptごとに始め、Attemptを終えるときに閉じる。Sandboxの中で止められたら、次にコマンドを始めるときに始め直す。
- Runnerは要求を受けると、LLMのTool呼出し（`datasource_query`・`datasource_describe`）と同じConnectorの処理を通す。Runの今の一覧（会話は依頼した人、タスクはタスクの範囲。同じRunの途中で使えるようになったものも呼べる）、操作のたびの権限の確かめ直し（Connectorの権限。依頼した人が今も使えるか、タスクのRunならタスクの範囲の中か、機密ならローカルLLMか。authorization.md §6）、読取り専用の強制、上限、ToolInvocationへの記録はすべて同じで、スクリプトからの呼出しだからといって範囲を広げない。呼べるのは、そのRunでエージェントにそのToolを出しているとき。
- 要求はRunnerのスレッドで1つずつ処理する（記録と接続の枠をDBで扱うため）。処理するのは、コマンドの終わりを待つ間（`shell`・`job_output`）、親が動き終えてジョブを待つ間とステップの区切りなので、親がモデルの応答を待っている間は、バックグラウンドのジョブから呼んでも応答が遅れることがある。
- 接続情報やtokenは通信路を流れず、Sandboxには結果だけが返る。結果の全体はToolと同じく `/workspace/input/connectors/{invocation_id}/result.csv` にファイルとして置き、ライブラリがそれを読んで行を返す。結果はモデルの文脈（RunEvent）には入れず、スクリプトにだけ返す。
- 1つのRunからの呼出しの回数（1,000回。Attemptをまたいで数える）と頻度（1分に120回。超えたらライブラリが待ってやり直す）に上限を設け、スクリプトの不具合で社内DBに大量の問合せが流れないようにする。
- 呼出しは、会話とRunの画面の作業の記録で、要求を処理したときに終わりを待っていたコマンド（`shell`・`job_output`）の下に「この間に処理したスクリプトからの照会」としてまとめて出す（どのジョブからの要求かは記録しないので、バックグラウンドのジョブからの照会は、別のコマンドを待つ間に処理されればその下に出る）（Connectorの名前、SQLと値、行数、失敗の理由。結果の行は出さない）。作業の記録の一部なので、見せる相手は作業の記録を見られる人だけで、チャットから起動した人には出さない（authorization.md §7.1）。
- system promptでは、`shell` と `datasource_query` を出しているRunにだけ、スクリプトから `yoriki_connector` で問い合わせられることと、行ごとに照会せず `IN` 等でまとめて読むこと、スクリプトは前面で動かすか `job_output` で待つことを案内する。

これにより、Connectorを使う処理の調整（SQL、照会の順序、突合の方法）は、Skillのスクリプトとして版を管理しながら行える。Sandboxからの任意の通信は引き続き許可しない。

#### 4.9.7 個人のConnector

個人のConnectorは、本人のOAuthのtokenで、本人のファイル（Google Drive、Microsoftの OneDrive・SharePoint）を読ませる（0.78）。tokenはログインでは取らず、使う人だけが業務画面で接続して同意する（SSOの有無と種類に関わらず同じ。§10.0）。

| 項目 | 内容 |
|---|---|
| 連携先 | Google・MicrosoftのOAuthのアプリを、SSOの設定（§10.0）とは別に、管理画面で種類ごとに1つ登録する（client ID、client secret（暗号化。§4.8）、テナントID（Microsoft）、Workspaceのドメイン（Google）、許可するメールアドレスのドメイン、有効・無効）。SSOと同じアプリを入れてもよい。permissionで判定し（authorization.md §10）、変更は監査ログに残す。無効にした連携先の個人のConnectorは使えない |
| 接続 | 本人が業務画面の `/connectors` で「接続」すると、プロバイダの同意の画面へ進み（PKCEと `state` を使う）、戻ったときに得たrefresh tokenを暗号化して保存する（UserOAuthToken）。接続したアカウントは自社のものに限る：Microsoftはテナントを固定し、GoogleはIDトークンの `hd` がドメインと一致することを確かめ、どちらもメールアドレスが許可したドメインにあることを確かめる（私物のアカウントのファイルを入れさせない） |
| scope | Google：`drive.readonly`（とアカウントを確かめる `openid`・`email`）。Microsoft：`Files.Read.All`・`Sites.Read.All`・`offline_access`（と `User.Read`）。本人に共有されたファイルとSharePointを読むため。テナントの設定によっては、テナント管理者の同意が要る |
| 個人のConnector | サービスごとに1人1つ。初めて接続したときに作り（範囲は個人、持ち主は本人）、本人のtokenで見られるもの全部を扱う（サイト・フォルダで絞らない）。本人は名前と説明を変えられる。名前は持ち主ごとに重ならなければよい。機密のフラグは持たない。管理画面（`/manage/connectors`）には出さない |
| 切断・再接続 | 本人が切断すると、プロバイダでtokenを失効させ（失敗しても続ける）、保存したtokenを消し、個人のConnectorを使えなくする。再接続すると同じ個人のConnectorに戻る |
| tokenの更新 | access tokenの期限が近ければ、tokenの行ロックを取ってから1つのWorkerだけがrefreshする（§4.9.5）。refresh tokenが失効していたら（`invalid_grant`）「再接続が必要」にして `/connectors` に出し、その間は使えない。本人を無効にしたときも使えない |
| 操作 | 両方のサービスに共通のTool `files_search`（名前と本文の語で探す。種類・更新日で絞れる）・`files_list`（フォルダの中。指定しなければ本人のドライブの直下と、Googleは共有ドライブ、MicrosoftはフォローしているSharePointのサイト）・`files_download`（読取り。harness.md §10.2）。検索の条件はエージェントに書かせず、引数からYorikiが組み立てる（サービスごとに書き方が違うため）。ダウンロードしたファイルは社内DBの結果と同じく `/workspace/input/connectors/{invocation_id}/` に置き、ファイルのID・版・hashを記録する（§4.9.3）。Googleの文書・スプレッドシート・スライドは、docx・xlsx・pptxに書き出して取る（Googleの書き出しの上限は約10MB）。ほかのGoogleの形式（フォーム等）とフォルダは取らない。Microsoftは、Microsoft Search API（`driveItem`）で本人のOneDrive・本人が見られるSharePointのサイト・共有されたファイルをまとめて探し、Officeの文書はそのまま取る（OneNoteのノートブック等は取らない）。1つのファイルは100MBまで |
| Adapter | サービスごとの処理はPluginにせず、本体のコード（`connector/files/`）に置く（OAuthの連携先の種類も本体の選択肢で、Registryの種類ごとの基底は社内DBのものなので）。サービスへの要求は本人のaccess tokenで行い、tokenの更新はその前に行う |
| 使える場所 | 本人の会話（`@` で選ぶのも、エージェントが一覧から探すのも、ほかのConnectorと同じ。修正チャット・Skillの編集の会話を含む）と、本人の個人のタスク（定義で選べる。手動実行・チャットからの起動・修正チャット。authorization.md §5.4・§6）。スケジュールの入口で使うのは、本人がスケジュールの入口を作る・変えるときに「個人Connectorを無人で使う」を有効にしたときだけ（スケジュールの入口ごと。§4.2）。定義で選んだ個人のConnectorのtokenが使えない（未接続・再接続が必要・連携先が無効）ときは、受付で断り、`/connectors` での再接続を案内する。Skillで宣言できるのは個人のSkillだけ（Skillの範囲の全員に見えるものだけを宣言できるため。authorization.md §5.1）。Draftの評価では使わない（評価は自動で何度も流すので、本人のファイルを読ませない。個人のConnectorを使うSkillの評価のケースは、ファイルを添付で渡して書く）。Skillのスクリプト（`yoriki_connector`。§4.9.6）からは呼ばない（Toolで取ったファイルを `/workspace/input/connectors/` から読む） |

## 5 実行と履歴と再開

### 5.1 永続オブジェクト

| オブジェクト | 主な記録 |
|---|---|
| Conversation（agentセッション） | 所有者、用途（会話・タスク・Skillの評価・タスクの修正）と、修正チャットならタスク、モデル設定とeffort（固定か自動か）、個人情報・機密情報を扱うか、予算を計上する部門（修正チャットはタスクの計上先を使う。§9.1）、メッセージ、進行中Run、最終更新の日時、アーカイブの日時、論理削除の印（削除した日時は監査ログで分かる）、ワークスペースを消した日時（これより前に始めたRunのsnapshotは戻さない。§8） |
| ConversationMessage | 送信元、本文、添付参照、順序、関連Run、停止で途中までの応答かどうか、client message ID、チャットから起動したタスクのRun（カード。送信元はシステム）。外部投稿はproviderのユーザーID・表示名・message IDを持ち、社内ユーザーIDは必須にしない |
| UserInstruction | 対象Run、種類、受付順序、反映状態、適用したCheckpoint、結果参照 |
| ClarificationRequest | 対象Run、質問ID・世代、本文・選択肢、期限、回答状態、採用した回答と外部message参照 |
| Run | 共通実行要求、起動Binding版、タスク版、固定したModelProfileの版とSkill Version、実行許可（誰の権限か・起動の種類・タスクの版。authorization.md §6）、実行したときのタスクの範囲と部門（結果・ログを見られる人の判定に使う。authorization.md §7.1）、状態、Manifest、予算の計上先（§9.1）、親Run、適用済み指示sequence |
| ExecutionAttempt | Run、親かサブエージェントか（サブエージェントならSubagent）、Worker、試行番号、lease、fencing token、開始・終了、失敗理由 |
| Subagent | 親のRun、起動したTool呼出し、種類、指示、固定したモデルの版とeffort、状態、ワークスペースのコピーの参照（終わったら消す）、返すテキストと返すファイル（Artifact）。RunEvent・ToolInvocation・UsageLedgerは、どの子のものかを持つ（harness.md §10.11） |
| RunEvent | 単調なsequence、イベント種別、表示用内容、モデル用の内容とモデルの履歴への効き方（harness.md §5）、時刻 |
| Checkpoint | Workspaceのsnapshotの参照（保存先・key・大きさ・SHA-256）と、それに反映されているRunEventのsequence、保存の前に止めたジョブ。snapshotの実体はagentセッションで確定した2世代を残し、最新の世代はこの行から求める（§7.9）。会話の文脈・Tool結果はRunEventから、指示の反映はUserInstructionから組み立てる |
| Artifact | 論理ID、BlobObject参照、hash、サイズ、MIME、所有者、agentセッション、Run（自動の保持期限は持たない。§8） |
| BlobObject / BlobLocation | 不変bytesのID・hash、backend_id・設定世代、object key、物理版、移行状態 |
| WorkspaceSnapshot | Adapter・format版、ファイルManifest、環境参照、Checkpoint、保存・検証状態 |
| ResultEnvelope | 確定済み業務結果、Schema版、成果物の論理参照 |
| ToolInvocation | 引数、実行権限、operation key、状態、結果参照 |
| Budget / BudgetSettings | 予算の計上先（部門・システムの枠）と部門ごとの月の上限の上書き、既定の上限（§9.1） |
| BudgetReservation | LLM呼出し1回分の予約額、計上先、Attempt（精算したら消す） |
| UsageLedger | 利用量、確定額、計上先、プロバイダ要求ID、見積もりかどうか（停止で打ち切った応答。harness.md §10.6） |
| Skill / SkillVersion / SkillDraft | 範囲（個人・部門・全社・システム）、所有者または部門、名前・説明、公開本文、Schema、使うTool、固定ファイル一覧、使うConnectorと操作・表の宣言、機密のフラグ、必要な能力、編集revision、元の版、scopeの最新の公開版 |
| Resource / ResourceVersion | 論理ファイルID、不変の原本Artifact参照、hash、形式、サイズ、検証結果、保持条件 |
| SkillAssetBinding | Skill Version、asset ID、表示名、用途、Resource Version、期待Schema、参照方法 |
| SkillAssetDraftChange | Draft、対象asset、元の版、候補Artifactまたは添付ID、差分、検証状態 |
| SkillChange | 依頼元、編集Run、本文・ファイルの差分、理由、公開結果、operation key |
| SkillEvaluationCase / SkillEvaluation | 評価ケース（依頼の文、添付、確認する観点、期待する業務結果、公開の前に必須か）。評価は、写したDraftの中身とrevision、比べた公開中の版、モデル、依頼者・編集Run、ケースごとの評価Run・機械的な検証・LLMの判定（§3.7.1） |
| RuntimeProfile / RuntimeProfileVersion | 名前・説明、有効か、既定か（1つだけ）。版はimage（repositoryとindex＝manifest listのdigest。Workerは自分のplatformのmanifestを解決し、そのdigestをAttemptに記録する）、契約番号、対応platform、Python版、資源上限（メモリ、CPU、pids、tmpfsの大きさ、コマンド・ジョブの時間、サブエージェントの時間）。中身を変えると新しい版を作る（§7.3） |
| PythonPackage | 追加してよいPythonのpackageのカタログ（§7.6）。名前（正規化したもの）、許す版の範囲（空ならどの版も）、メモ、停止 |
| EnvironmentRevision / PackageBundle | 会話の追加のPython環境（§7.6・§7.7）。revisionは会話、元のrevision、image digest（platformのmanifest）、platform、Pythonの版、直接頼んだpackageと版、入っているwheelの全件。bundleは1回の追加で入れたwheelの完全なlock（名前・版・sha256・保管したBlobObject） |
| TaskDefinition / TaskDefinitionRevision | 範囲（個人・部門・全社・システム）と持ち主・部門、個人タスクの予算を計上する部門（§9.1）、名前、停止、チャットから起動できるか（名前・停止・印は版の外）、今の版。版は説明、プロンプトのテンプレート、使うSkillと固定の版、Connector、モデル設定とeffort（空なら既定）、機密、入力の項目（名前・型・必須・選択肢）、業務結果Schema（なければSkillのもの）、結果の通知（出口・対象イベント・通知内容・通知の書き方。初期は1つ）、対話の出口（任意。§4.6）、保存した人 |
| Plugin / PluginExtension / PluginFailure | Pluginはplugin_id、名前、版、本体のものか、有効か、配備されているか、登録の確かめに通らなかった理由、deprecated（理由・代わり）、自己診断があるか。PluginExtensionはextension_id、Plugin、拡張種別、名前、設定Schema、対応能力、今の宣言にあるか。PluginFailureは実行時の観察（Adapter・Pluginの版・日ごとの予期しない失敗・timeoutの件数と最後のエラー）（§3.11.1・§3.11.4） |
| TriggerBinding / TriggerBindingRevision | 安定ID、入口のAdapter（extension_id）、認証参照、タスク（範囲と部門はタスクと同じ。1つの入口が起動するタスクは1つ。付け替えない。1つのタスクに複数の入口を付けられる）、名前・鍵と鍵を作った人・停止（版の外）、設定版（取り出す項目の名前とpath、イベントIDの場所、大きさの上限） |
| TriggerReceipt | 起動Binding、外部イベントID、入力hash、対応Run・会話操作、受付時刻 |
| NotificationBinding / NotificationBindingRevision | Plugin、通知の書き方、対象イベント、通知内容、Destination版、許可項目。初期（1つのタスクに1つの結果通知）は別のModelにせず、TaskDefinitionRevisionの項目（出口・対象イベント・通知内容・通知の書き方）にする（§4.3）。Runは受付時にDestinationの版を固定する（§4.1） |
| InteractionBinding / InteractionBindingRevision | Channel Plugin版、接続・Destination版、スレッド方針、返信モード、通知イベント。初期（1つのタスクに1つの対話の出口。SlackとDiscord）は別のModelにせず、TaskDefinitionRevisionの項目（対話の出口）にする。スレッド方針・返信モード・イベントは決まった値で、項目にしない（§4.6） |
| ChannelConnection | 連携の接続（§4.6）。Adapter（extension_id）、名前、資格情報（Slackは Bot token・Signing secret、Discordは Bot token・Public Key・guild ID。暗号化して保存）、確かめた接続先（Workspaceのteam ID・名前、botのuser ID。Discordはguild）、停止。常時接続で受けるものは、受信の担当（listenerと期限）と最後の受信の状態（つないだ日時・エラー） |
| ExternalThreadBinding | Run・Conversation、対話Binding版、provider・接続・チャネル・thread参照、親message、作成操作key、状態。初期は、Run（1つに1つ）、対話の出口の版、接続、channel ID、親メッセージの `ts`、状態（作成待ち・作成済み・確認待ち）、スレッドへのリンク |
| ChannelMessageReceipt | provider・接続・event／message ID、投稿者ID・表示名、thread、質問世代、本文hash、受付・適用結果。初期は、接続、種類（返信・ボタン）、重複のキー（`event_id` 等）、team ID・channel ID・スレッドの `ts`、投稿者のuser ID・表示名、本文（返信の文・選んだ値）、対象の確認、結果（回答に確定・選択を保持・受け付けない・照合できない）と理由 |
| Destination / DestinationRevision | Adapter（extension_id。webhook・zapier・in_app、対話の出口のslack・discord。Teamsは後で足す）、使ってよい範囲（個人・部門・全社・システム。個人はYorikiが作る共通の画面の通知だけ）と部門、署名の鍵（暗号化して保存。版に入れない）、停止。版は宛先のURL（資格情報を含みうるので暗号化して保存し、画面にはホストと末尾だけを出す）、機密の結果を送ってよいか（既定は送らない。§4.4）。対話の出口の版はURLの代わりに接続とchannel ID（と選ぶための表示名）を持つ（§4.6） |
| Delivery | Run、RunEvent（event_idはRunのIDとイベントの順序）、Destinationの版（配信キーはこの2つ）、確定内容（送る内容をRunの終わりに組み立てて保存する）、配信状態、送った回数、次回試行時刻、配信中の期限（§4.5）。対話の配信は、確認（質問の配信のキー）と外部thread参照（ExternalThreadBinding）を持つ（§4.7） |
| DeliveryAttempt | 試行番号、受付結果（受付確認・一時的な失敗・失敗・届いたか分からない）、HTTPの状態コード、エラー（応答の本文は保存しない） |
| FileLink / FileFetch | 出口へ渡した成果物の取得用のtoken（試行・成果物、tokenのハッシュ、期限、取得した回数）と、取得の記録（返したか、返さなかった理由、IPアドレス、User-Agent。§4.4） |
| Notification | 画面の通知。受け手、配信、Run、タスクと送ったときのタスクの名前、イベント、既読の日時（§4.4） |
| LLMConnection | プロバイダ種別、API key（暗号化して保存）、base URL、timeout、同時実行数・rate limit（§4.8） |
| LLMConnectionLease | LLMの呼出し1回分の枠（接続、保持者、開始、期限。§4.8） |
| ModelProfile / ModelProfileVersion | 接続、モデル名、token上限、単価、対応能力、受け付けるeffortの値と既定、使わせる範囲を版付きで保持（§4.8） |
| 接続（DatabaseConnection等。種類ごと） | 種別、接続先、認証方式、資格情報（暗号化して保存）、接続のタイムアウト、同時実行数の上限（§4.9.1） |
| Connector / ConnectorVersion | 使う接続（接続がextension_idでAdapterを指す）、範囲（個人・部門・全社・システム）と部門、公開する範囲、上限、機密のフラグ、宣言した操作（§4.9） |
| Connectorの書込みの許可 | 書込みの操作を加えるときに、許可した操作と対象、実行前に利用者の確認を必須にするか（harness.md §10.7）を持たせる（今は持たない） |
| OAuthの連携先 | 個人のConnectorのOAuthのアプリ。種類（Google・Microsoft）、client ID、client secret（暗号化）、テナントID・Workspaceのドメイン、許可するメールアドレスのドメイン、有効・無効（§4.9.7） |
| UserOAuthToken | 社内ユーザー、連携先、接続したアカウント（メールアドレス）、scope、暗号化したaccess token・refresh token、有効期限、状態（使える・再接続が必要。§4.9.7） |
| 基盤の設定 | ワークスペースの保存期限（日数。§8）。管理画面（`/manage/settings`）で変える。1行だけ持つ |
| 監査ログ | 誰が、いつ、どのagentセッションをアーカイブ・削除したか等の操作の記録。agentセッションへの外部キーを持たず、物理削除の後も残す（§8）。専用のModelは作らず、django-auditlogの記録（LogEntry。Conversationを登録し、変わった列と操作した人を残す）を使う |

用語を次のように定める（0.47。実装はこれから。docs/status.md §4）。

| 用語 | 意味 |
|---|---|
| タスク | 業務の定義（入力、プロンプト、Skill、出口等）。Webhook等で起動される |
| タスクの実行 | タスクを1回動かしたもの。本番の実行は1つのagentセッションになる。修正チャットの中で動かしたものは、そのagentセッションの中の作業とする（§11.11） |
| 会話 | 利用者が話す画面 |
| agentセッション | 1つの会話画面（修正チャットを含む）、または本番のタスクの実行1回、Draftの評価のケース1回をまとめた概念で、Model `Conversation` にあたる。履歴と入力を持つ。今のシェルのセッション（§7.5）やログインのセッションと区別するため、この名前で呼ぶ |
| ワークスペース | agentセッションの作業ファイル（`/workspace/work`・`/workspace/output`）。agentセッションより寿命が短い。保存するかは §7.9 の保存基準で決める |
| Run | Workerを起動する単位。親の動きをひとまとめにした記録と、親のモデル・版の固定の単位（利用者が明示してモデルを切り替えれば、実行中のRunも切り替わる。§4.8）。話の区切りではない。agentセッションの中に直列で、時系列に並ぶ。親が動き終え、ジョブとサブエージェントがなくなった時点で終わる |
| Attempt | 親またはサブエージェントを1つのWorkerで動かす1回分。Workerとコンテナを使うのはAttempt |
| tool call | モデルがToolを呼ぶこと。コマンドもサブエージェントも、これで始まる |
| コマンド | `shell` で動かす1つの実行。親のコンテナの中で、呼出しごとに別の `docker exec` として動く |
| ジョブ | 裏で動いているコマンド。親は待たない |
| サブエージェント | 別のAttemptで、親のワークスペースのコピーの上で動く子。テキストとファイルを親へ返す（harness.md §10.11） |
| 依頼 | 利用者の1回の発言 |

全部をまとめる総称は置かない。裏で動くものの決まりは「ジョブとサブエージェント」と書く。

```
agentセッション（履歴、入力）
├─ ワークスペース（0か1つ）
└─ Run（直列）
   ├─ 親のAttempt ─ コンテナ ─ コマンド、ジョブ
   └─ サブエージェントのAttempt ─ 別のコンテナ ─ ワークスペースのコピー
```

利用者の発言と、ジョブ・サブエージェントの完了は、親が動いていれば親へ渡し、動いていなければ親を起動する。動いている間は、利用者がいくつでも発言でき、1つのagentセッションの中で複数の話が混ざってよい。Workerを使っているかはAttemptで、確定してよいかはRunの状態で判断する。Runが終わった後の発言は、同じagentセッションに新しいRunを作る。単なる応答や相づちも区別しない。同じ会話の中では、Runが分かれてもモデルの文脈とワークスペースを必ず引き継ぐ。新しいRunは、前のRunの文脈をそのまま先頭に置き（長ければ圧縮する）、ワークスペースは最新のsnapshotから戻す（harness.md §5.6、§7.9）。本番のタスクの実行は1つのRunで、別のときのトリガーで起動した実行へは文脈も `work` も `output` も引き継がない。Skill編集の関連Runも同じ会話に直列に並ぶので、同じワークスペースを同時に書き換えない。評価のRunは別のagentセッションで動く。

親、ジョブ、サブエージェントの利用量は、agentセッションで合算して見られるようにする。

すべてのTrigger Pluginは同じRunとExecutionAttemptを使う。自動実行の依頼文と結果を履歴へ残し、Web画面や設定した外部スレッドから確認・続行できるConversationへ紐づける。Task Definitionは再利用する設定、Runはその一回の実行である。QClusterの内部taskと業務用のTask Definitionを同一のデータとして扱わない。

### 5.2 実行の流れ

1. Trigger Adapterがチャット・Webhook等を認証・正規化し、タスクまたは会話設定から共通の実行要求を組み立てる。追加指示・確認回答は既存Runの会話処理へ渡す。
2. APIが認証、権限、添付上限、同時実行数、予算の残額、TriggerReceiptの重複を検証し、Run・Manifest・起動・対話・通知・モデル（ModelProfileの版）・予算の計上先の固定を作成する。Connectorは固定せず、発言を取り込むたびに今の権限（タスクはタスクの範囲）で一覧を作り直す（harness.md §10.2）。予算の予約はLLM呼出しごとに行う（§9.1）。
3. 同じDB transactionでOutboxを記録する。DispatcherがQClusterへRun IDを通知する。
4. WorkerがRunを原子的にclaimし、Attemptとleaseを作成する。
5. 固定されたSkillと必要な内容を読み込む。コマンド処理が必要な場合は、許可された添付・資料と実行環境を復元してSandboxを起動する。
6. RunnerがLLMとToolを反復し、結果を記録する。Tool前後の安全な区切りで追加指示と取消を確認する。Python依存の追加はEnvironment Revision、Skillの変更はSkill Draftとして管理し、Workerを手放す前にCheckpointを確定する。
7. 未反映の指示がなく、ジョブとサブエージェントも残っていないことを確認し（残っていれば§5.3の待ちへ移る）、成果物と必要な最終Workspace snapshot（答える人がいないRunでは作らない。§7.9）を保存・検証する。業務結果Schemaを検証し、ResultEnvelope、Checkpoint（snapshotを作ったときだけ）、完了イベント、設定済み通知の配信Outboxを同じDB transactionで確定してRunを完了する。通知候補が不正なら標準形式を使う。配信は確定後に非同期で行い、人間も同じConversationで結果を確認できる。
8. 必要な永続化を確認してWorkspace Persistence Adapterで一時領域を解放し、Sandboxを削除する（予算の予約はLLM呼出しごとに精算する。§9.1）。Skill編集Runでは公開結果またはDraft参照を残す。

QClusterは実行通知を担う。実行状態の正本はPostgreSQLに置き、QClusterの結果テーブルをRun履歴として使用しない。Outboxの再送による重複通知はRunのclaimで吸収する。

### 5.3 状態遷移

```mermaid
stateDiagram-v2
  [*] --> QUEUED
  [*] --> WAITING_SLOT: 同時実行数の上限（タスクの実行）
  WAITING_SLOT --> QUEUED: 空いた
  WAITING_SLOT --> CANCELLED: 取消
  WAITING_SLOT --> FAILED: 空き待ちの期限切れ
  QUEUED --> RUNNING: claim
  RUNNING --> WAITING_USER: 入力要求
  WAITING_USER --> QUEUED: 回答受付（Attemptを手放していた）
  WAITING_USER --> RUNNING: 回答受付（ジョブが動いていて同じAttempt）
  RUNNING --> WAITING_BACKGROUND: 親が動き終え、ジョブかサブエージェントが残る
  WAITING_BACKGROUND --> RUNNING: 発言か完了（ジョブが動いていて同じAttempt）
  WAITING_BACKGROUND --> QUEUED: 発言か完了（Attemptを手放していた）
  WAITING_BACKGROUND --> CANCELLED: 取消（サブエージェントもAttemptもない）
  WAITING_BACKGROUND --> CANCELLING: 取消要求
  WAITING_BACKGROUND --> RETRY_WAIT: 復旧可能な障害かAttemptの上限
  WAITING_BACKGROUND --> FAILED: 復旧不可または上限到達
  RUNNING --> RETRY_WAIT: 復旧可能な障害かAttemptの上限かWorkerのdrain
  RETRY_WAIT --> QUEUED: 再実行
  RUNNING --> COMPLETED: 保存完了
  RUNNING --> FAILED: 復旧不可または上限到達
  QUEUED --> CANCELLED: 取消（サブエージェントが動いていない）
  QUEUED --> CANCELLING: 取消要求（サブエージェントが動いている）
  WAITING_USER --> CANCELLED: 取消（動いているものがない）
  WAITING_USER --> CANCELLING: 取消要求（ジョブかサブエージェントが動いている）
  RETRY_WAIT --> CANCELLED: 取消（サブエージェントが動いていない）
  RETRY_WAIT --> CANCELLING: 取消要求（サブエージェントが動いている）
  RUNNING --> CANCELLING: 取消要求
  CANCELLING --> CANCELLED: 停止確認
  WAITING_USER --> FAILED: 回答期限切れ
  RETRY_WAIT --> FAILED: 上限到達
  CANCELLING --> FAILED: 停止できない
```

親が動き終えても、ジョブかサブエージェントが残っていれば、状態は「裏で作業を待っています」（WAITING_BACKGROUND）になる。親が動き終え、どちらも残っていない時点で確定する。終わったジョブとサブエージェントは親を起こすので、最後の確定はいつも親の動きの後になる。

| | 会話 | タスクの実行 |
|---|---|---|
| 全部止まったとき | 親の応答で一区切り。次の発言を待つ | 業務結果と配信を確定し、終える |

タスクは、終わる時点でジョブとサブエージェントも全部終わっている前提とする。親が終えようとしたときに残っていれば、親へ知らせ、LLMが待つか止めるかを決める。全部なくなってから、親が業務結果を確定する（残っている間の `submit_result` はエラーで返す）。強制で止めるのは時間の上限を超えたときだけ。

確認待ち（WAITING_USER）の間のWorkerとコンテナは、ジョブで分ける。ジョブとサブエージェントは確認待ちの間も動き続ける。

| 確認待ちの間 | Worker・コンテナ | ワークスペース |
|---|---|---|
| ジョブが動いていない | 空ける | 保存して片付ける。回答で展開し直す |
| ジョブが動いている | 動いている間は使う | そのまま。全部止まってWorkerを手放すときに保存する |

ジョブが動いている間はAttemptを手放していないので、回答は同じAttempt、同じコンテナへ渡す。snapshotを展開するのは、新しいAttemptを始めるときだけ。確認待ちの間に終わったジョブとサブエージェントは親を起こさず、回答で動き出すときに結果も渡す。全部止まってWorkerを手放すときは、終わったジョブの出力をワークスペースに残して保存し、回答で動き出すときに知らせる。タスクの実行の確認待ちも同じで、終わるまでsnapshotは消えない。対話先があれば質問を既存スレッドへ配信し、初回だけスレッドを作成する。完了後に「続き」を依頼する場合は同じagentセッションに新しいRunを作る。

確認待ちの間にWorkerやコンテナが失われても、Runは確認待ちのままにする（利用者の回答を無駄にしない）。回答が来たら新しいAttemptを最後の保存から始め、失われたものを親に知らせる（§5.4）。裏の作業を待つ間に失われたときは、親に知らせるためRETRY_WAITへ移る。

回答期限が切れたら、ジョブかサブエージェントが動いていても、待たずにRunを失敗にする。回答がなければ作業を進められないため。Workerは失敗になったことに気づいたらジョブごとコンテナを片付ける。このとき成果物の回収もワークスペースの保存もしない（作業ファイルは最後の保存まで戻る）。残ったサブエージェントの操作と結果は、下の停止と同じく親のRunの状態を確かめて断る。

画面上の「停止」は取消要求として処理し、停止確認までは「停止中」と表示する。agentセッションの停止で、親もジョブもサブエージェントも全部止まる（1つずつ止める画面は作らない。親は自分の判断で止められる）。モデルの応答の途中でも打ち切り、途中までの応答は会話と修正チャットに残して次のRunの文脈に入れる（harness.md §10.8・§11.2）。停止前に保存できた途中結果とCheckpointを残し、会話と修正チャットでは次の発言の新しいRunで続けられる。答える人がいないタスクの実行は続けず、ワークスペースを消す（§8）。親がWorkerを手放していても、サブエージェントが動いていれば、停止はいったん停止中（CANCELLING）にし、動いているものが全部止まったことを確かめてから終わりの状態へ移す。止めるまでの間、子のConnector操作や結果の記録は親のRunの状態を確かめて断る。断るのは停止中と終わった後だけで、親が順番待ち（発言・子の完了・Attemptの上限・Workerのdrainで戻ったとき）の間は、子は動き続ける。ブラウザを閉じる・切断する操作は停止要求として扱わない。

ジョブやサブエージェントの失敗は親へ伝える。LLMが無理と判断したら失敗にし、別のやり方で動かせるなら続ける。

Skill公開等の確定済み操作や外部への配信はRun停止だけで巻き戻さない。停止結果に完了済み操作を示し、必要な切戻しは該当する管理Toolの操作として行う。未送信Deliveryを取り消す場合は配信操作として権限を検証し、HTTP送信が開始済みで結果不明の場合はその状態を表示する。

### 5.4 再開に必要なファイル

会話履歴だけではshell作業を再開できない。Workspaceを使うRunのCheckpointは、その時点の再開用Workspace snapshotと対応させる。入力とマスター資料は版とhashで復元し、作業ファイルはsnapshotから復元する。Sandbox・Workspaceを作らないテキスト処理ではCheckpointを作らない（会話の文脈はRunEventから組み立てる。harness.md §11.1）。

MVPではworkspace.file_snapshot Adapterで、Workerを手放す前に、サイズ制限付きでworkとoutputを保存する（保存するRunと場面は §7.9 の保存基準）。残すのは確定した2世代で、保存した後のコンテナに残すものはない。保存に失敗したら再試行し、それでも駄目なら失敗にする（黙って進めない）。実行中のプロセス、開いたファイルハンドル、メモリ状態は保存しない。Workerやコンテナが落ちたら、最後の保存より後の作業ファイルが失われたことをLLMに伝え、LLMが確かめて作り直す。発言、返答、Toolの結果等の文脈はDBに残る。

Checkpointはmanifest、状態、snapshotをStorage Backendへ保存・検証できた時点でDB参照を確定する。未確定snapshotは後で回収する。再開用snapshotとユーザー向け成果物は保存種別と消す条件を分ける（§8）。

Pythonの仮想環境とpackage cacheはsnapshotへ含めない。会話のEnvironment Revision（§7.6）を、同じimage digest、platform、Python ABI、依存lock、保管済みwheelから、Sandboxを起動するたびに再構築する。実行時のpackage追加は不変のEnvironment Revisionを新たに作り、元のRun Manifestは変更しない。

Skill Draftと公開結果はControl Planeへ永続化し、Workspaceに依存させない。編集RunのCheckpointにはDraft ID、revision、operation keyを記録する。再開時に更新済みであれば競合を検出し、公開済みであれば同じ公開結果を返す。

Skillファイル編集の候補もArtifact Storeへ保存し、Draftから参照する。編集中RunのWorkspaceを削除しても候補と原本は失われない。公開前の候補を通常の業務Runが最新版として参照することはなく、Draftを試す評価Runだけへ供給する。

指示の反映はUserInstructionの状態と、反映したときに記録するRunEvent（`message.user`）で持つ。別Workerで復元したときに、すでに適用した指示を二重処理せず、未適用の指示を順に取得できるようにする。

### 5.5 実行中の追加指示

追加メッセージは先にDBへ保存し、受付結果を即時に返す。UserInstructionに対象、種類（親へ渡す発言 `CURRENT`・編集のRunの依頼 `NEXT`）、受付順序、反映状態（`RECEIVED`・`APPLIED`・`STARTED`（編集の依頼から新しいRunを始めた）・`DISCARDED`）を持たせる。利用者は発言の種類を選ばない。修正の依頼も別の作業も、Skill（`/`）・Connector（`@`）を指定した発言も、親が動いていれば親へ渡し、そのときの依頼した人の権限で進める（§3.2、harness.md §10.1・§10.2）。`NEXT` は、Skill・タスクの編集のRunのように対象とToolを始めるときに固定するものだけに使い、今のRunが終わってから始める。受付と反映完了を区別し、ユーザーが修正の適用を確認できるようにする。

現在の作業への指示は、実行中のToolが完了した区切り、または安全に停止できる地点で取り込む。取り込んだ時点で`APPLIED`にしてRunEventに記録し、結果の再生成が必要なら「条件を反映して再実行中」と表示する。受付時点で進行中のコマンドをすでに変更できたかのように表示しない。緊急の停止は指示の通常順序待ちにせず、取消経路を使う。

追加指示による変更は元のメッセージの上書きではなく、順序付きの実行指示として記録する。Skillの固定版、予算、Tool権限を暗黙に変更しない。追加添付は権限・容量・hashを検証し、入力追加イベントとして対象Runへ関連付ける。既存の入力ファイルを上書きしない。

Runの完了確定と追加指示の受付は同じRunに対する排他制御またはrevision検証で直列化する。完了前に受け付けた指示が未処理なら、回答済みとしてRunを終了しない。すでに完了していた場合は新しい続行Runへ関連付け、その扱いをユーザーに表示する。再送されたメッセージや回答はclient message ID・質問IDにより重複適用しない。

確認への回答は、Web画面・Teams・Slack・Discordのどこから届いてもClarificationRequestへ関連付けて同じRunを再開する。回答内容がまだ不足する場合は確認待ちを継続し、外部対話は同じスレッドで再質問する。「次にこれもして」という別作業も追加の発言で、そのRunを起動した本人（Yorikiのアカウントに紐付いた人）からのときだけ受け付ける。入口から起動したRunの外部の参加者や、起動した本人以外の参加者からの別作業は受け付けない（authorization.md §6）。未回答で待機しているRunを勝手に飛ばさず、確認待ちの間の発言は回答として扱う（§11.4）。確認待ちの間の発言で指定したSkill（`/`）・Connector（`@`）は、受付のときに今の権限で確かめ（使えなければ理由を返して受け付けない）、本文を回答にして、再開のときに取り込む。指定だけで本文も添付もない発言は回答にならないので受け付けない。再開する前にRunが終わったら、指定は捨て、回答の本文を新しい依頼にはしない。

Skill更新要求は管理用の関連Runへ渡す。進行中の業務Runへ直ちに適用する必要があれば、そのRunには追加指示として条件を伝え、次回以降のためのSkill公開と分けて記録する。公開済みの新Skillを進行中Runへ暗黙に差し替えない。

## 6 分散Workerへの拡張

### 6.1 段階的な移行

| 段階 | 実行方式 | ファイル管理 |
|---|---|---|
| MVP | 同一ホストのQClusterとRunner | 選択したLocal／S3 BackendとWorkerローカルWorkspace |
| 小規模増強 | 同一ホストの実行枠を増やす | 容量と同時実行数を制限 |
| 同じネットワーク内で増強 | QClusterだけを動かすWorkerサーバーを追加し、同じDBから仕事を取得する | 共有のS3等のStorage BackendとWorkerローカルWorkspace |
| 用途別Worker | 文書処理、分析等の能力に応じて配分 | Runtime Profile別に配置 |

初期はQCluster内でRunnerを動かせる。エージェントの実行を別のサーバーに出す場合は、QClusterだけを動かすWorkerサーバーを追加する（同じimage、同じDB、共有のStorage Backend。保存先はS3等とし、Localは使えない。deployment.md §3.2）。DBの認証情報を持つため、Control Planeと同じ信頼範囲のサーバーに限る。Django Q2のクラスタは1つにし、どのQClusterもエージェントの実行と配信・Outbox・清掃等の軽い処理を受け持つ。処理の量はQClusterの数で調整する。Runがworkerを占有して軽い処理を待たせないよう、1つのQClusterで同時に動かすRunの数に上限を設ける（deployment.md §3.2）。アプリサーバーでQClusterを動かさず、Workerサーバーだけで動かせば、アプリサーバーにはDockerソケットが要らない。

すべてのサーバー（アプリ、Worker、DB、エッジ）は同じ私設ネットワークに置き、私設ネットワークの外のサーバーでの実行は想定しない。WorkerサーバーはDBとS3へ私設ネットワークの中で接続し、外からの接続を受けない。Workerに関するものは公開のホスト名に出さない。

将来の選択肢（現時点では実装しない）：信頼範囲の異なるホストでエージェントを実行する必要が生じた場合は、DBへ直接接続しないWorker Daemonと、私設ネットワークの中だけで受け付けるWorker用の内部APIを検討する。

### 6.2 Worker契約

Workerはworker_id、承認済みruntime profile、OS/architecture、Python ABI、利用可能な実行枠、バージョン、heartbeatをDBに登録する。Control Planeが適合するRunだけを割り当てる。WorkerのRunnerは次の操作を、apiと同じモジュールの呼出しとしてプロセスの中で行う（HTTPの内部APIは使わない）。

| 操作 | 役割 |
|---|---|
| Worker登録 | 能力申告 |
| claim | 実行枠に応じたRun取得 |
| heartbeat | lease更新と取消状態確認 |
| 追加指示の取得 | 最後に取り込んだsequence以降の追加指示・回答を取得 |
| イベント登録 | sequence付きイベント登録 |
| Checkpoint | 再開状態の確定 |
| 完了 | 成果物参照と実行結果の確定 |
| package要求 | 検証済みpackage bundleの要求と環境revisionの登録 |
| Skill操作 | 委任されたSkill本文・ファイル操作。ユーザーと対象scopeも再検証 |
| 通知候補登録 | 固定Bindingへの通知候補登録。項目・成果物の送信権限を検証し、完了前には配信しない |
| LLM呼出し | 固定したModelProfileでのLLM呼出し。同じプロセス内のProvider Adapterを通す。API keyはControl Planeと同じ信頼範囲のサーバーの中だけで使い、Sandboxへ渡さない（§4.8） |
| Connector操作 | Connector（同じプロセス内のConnectorの処理）を通した操作の実行。Connectorの今の版の境界と、Runの権限で許された操作だけを受け付け、fencing tokenを照合する（§4.9） |

各操作では、対象Attemptのleaseとfencing token（§6.3）、Runの実行許可・Binding・ModelProfileを照合し、対象Attemptのファイル・LLM・Connector操作・イベント操作だけを許可する。WorkerサーバーはDBの認証情報とSecretを持つので、Control Planeと同じ信頼範囲のサーバーに限る。Workerは信頼された運用コンポーネントであり、Sandboxとは権限を分ける。

package要求・Skill更新・通知準備は、Runに許可された操作と対象に限る。Workerで動くことだけを理由に全社Skillを編集できる設計にはしない。イメージとwheelのcacheは内容hashをキーにし、可変な仮想環境をRun間で共有しない。

Skillのファイルは各Workerの固定ディレクトリに置き続けず、Manifestに含まれるResource Versionから取得する。配布時にhashとアクセス権を検証し、同じファイル名の別版や別Skillのファイルを取り違えない。cacheは不変のbytesだけを共有し、取得時には毎回アクセス権を確認する。

### 6.3 重複実行と障害復旧

実行通知はat-least-onceを前提とする。claimはDB transactionで行い、有効なleaseのあるRunを重複取得しない（親とサブエージェントは別々のAttemptで、それぞれをclaimする。同じ親、同じ子を重複して取得しない）。leaseにはAttemptごとに増加するfencing tokenを付け、イベント、Checkpoint、成果物公開、LLM要求、Connector操作、package要求、Skill更新・公開、通知候補登録を受け付ける側で現在のtokenを照合する。

heartbeatが途絶えてleaseが失効したRunは、Reconcilerが復旧対象にする。古いWorkerが後から戻っても結果を確定できない。古いSandboxを確実に停止できない場合、ローカル計算が一時的に二重に走る可能性は残るため、Worker側にもlease失効時の停止処理を実装する。

各Notification Pluginの配信は4.5節の配信キーと再送規則で管理する。確定したDeliveryはエージェントのAttemptから独立して配送し、配信Worker同士でも同じDeliveryを同時にclaimしない。fencingだけで外部の二重受信は防げないため、event_idによる受信側の重複処理を組み合わせる。今後追加する非冪等な外部書込みToolも、operation keyや相手先API・実行結果の照合を設計し、結果不明の操作を無条件に再実行しない。

LLM呼出しが成功した直後に応答保存に失敗した場合も、呼出しの完全な一回性は保証できない。要求と応答をLLM経路（Provider Adapter）側で記録し、結果を再利用できる範囲を増やす。結果不明の呼出しの再送は追加費用が発生し得るものとして扱う。

## 7 WorkspaceとSandboxの設計

### 7.1 ディレクトリ

| パス | 権限 | 用途と保持 |
|---|---|---|
| /workspace/input | RO | 同じ会話でそれまでに送った添付すべて（前の依頼の添付も残る。タスクの実行と修正チャットは除く。§7.9）。原本はArtifact Storeに保存し、Attemptごとに置き直す。同じ名前の添付は「名前 (2).拡張子」のように分ける。添付のファイル名は200文字までで、UTF-8で230バイトまでに切る（多くのファイルシステムの255バイトから、重なりで付ける「 (2)」等の分を残す） |
| /workspace/input/subagents/{子のID}/ | RO | サブエージェントが返したファイル。親はここから自分の `work` や `output` へ写す（harness.md §10.11） |
| /workspace/input/connectors/{invocation_id}/ | RO | Connector操作の結果（CSV、ダウンロードしたファイル等）。Artifactから展開する（§4.9） |
| /workspace/master | RO | 使うSkillに紐付いた資料、マスター、テンプレートの固定版 |
| /workspace/work | RW | 中間ファイル。ワークスペースが消えるまで残す（§8） |
| /workspace/output | RW | 成果物候補。管理側が検証して永続化 |
| /workspace/env | RW | Run専用Python仮想環境。イメージのPythonの上の薄い環境（`--system-site-packages`）で、追加したpackageだけを持つ。snapshotに入れず、Sandboxを起動するたびに会話のEnvironment Revisionから入れ直す（§7.6）。コンテナを片付けるときに削除 |
| /tmp | RW | サイズ制限付きtmpfs。コンテナ終了時に破棄 |

同じ会話の中では、前の依頼の作業ファイルを使えるようにする。添付は会話のものをすべて `/workspace/input` に置き、`/workspace/work`・`/workspace/output` は最新のsnapshotから戻す（§7.9）。新しいRunの最初の発言には、それまでの添付の一覧を添えてエージェントに知らせる。

Checkpointの管理情報はSandbox外に保存する。エージェントが書いたファイルを権限や実行状態の正本として使わない。HOMEと各種キャッシュはworkまたはtmp配下へ設定する。

Skillのファイルは、例えば`/workspace/master/skills/{skill_id}/{asset_id}/`配下へ展開する。実際のpathはサーバーが生成し、表示名からのパストラバーサルやSkill間の名前衝突を防ぐ。エージェントの編集はwork上のコピーで行い、Skillの更新候補として回収するには対象Draftとasset IDを管理Toolで指定する。

### 7.2 実行制限

```yaml
# 動的Sandbox生成時に強制する設定例
network_mode: none
user: "10001:10001"
read_only: true
cap_drop: [ALL]
security_opt: ["no-new-privileges:true"]
pids_limit: 256
mem_limit: 2g
memswap_limit: 2g
cpus: 2
tmpfs:
  - /tmp:size=256m,mode=1777
```

これは制限方針の例であり、完成したComposeサービス定義ではない。input・masterはROのbind mountで、指定できるhost pathをLauncher側で固定する。work・output・envはコンテナの中のtmpfsに置き、コンテナの外へのマウントは作らない（サブエージェントはコピーで動き、Workerにも固定しないので、共有のためのマウントは要らない）。privileged、host network、host PID、デバイス、DockerソケットはSandboxに渡さない。標準seccompを維持し、対応環境ではAppArmor等も使う。

CPU・メモリ上限ではディスク書込み量を制限できない。初期のwork、output、envは、それぞれ大きさを制限したtmpfs（Runtime Profileの `work_mb`・`output_mb`・`env_mb`）で管理し、そのメモリもコンテナ上限に含める。packageの展開サイズと処理用メモリを合わせてRuntime Profileの上限を決める。作業ファイルの大きさはメモリの範囲に限られ、プロセスとコンテナのメモリ上限を分け合う（割り切る。大きなファイルが必要になったら、大きさの制限付きのディスクを足す）。大容量用途では専用filesystemのproject quota等へ移行する。bind mount先への定期的なサイズ確認だけを容量制限として扱わない。

Linuxコマンドの禁止リストを主要な防御にしない。ネットワーク、mount、UID、資源制限で境界を強制する。Dockerはホストkernelを共有するため、Sandboxは既定でgVisor（runsc）で動かし、コマンドのシステムコールをホストのkernelに直接届けない（対策の5）。さらに厳密な敵対コード隔離が必要になった段階では専用実行ホスト、microVM等を再評価する。

受け入れる残存リスクとして、Workerサーバー（§6.1）はqclusterのプロセスにDBの認証情報とLLMのAPI key・Connectorの接続情報を持つため、Sandboxからホストへ脱出されるとこれらが漏れる。Sandboxで動くのはLLMが生成したコードで、LLMへは社外から届いた請求書・契約書等も入力されるため、文書に仕込まれた指示（プロンプトインジェクション）で悪意のあるコードが動く可能性はゼロにできない。一方、ネットワークがなく権限を外したSandboxから脱出するにはカーネルやruncの脆弱性が必要で、起きる可能性は低いが、起きた場合の影響は大きい。対策は次の順に行う。

| 順 | 対策 | 時期 |
|---|---|---|
| 1 | 本節の制限が必ず適用されていることを、Launcherの自動テストで確認する（特権モード、Dockerソケット・ホストのディレクトリのmount等の設定ミスを防ぐ） | MVP |
| 2 | ホストのカーネル、Docker、runcを更新し続ける（自動更新と定期的な再起動） | MVP |
| 3 | Sandboxを起動するWorkerサーバーと、利用者の要求を受けるアプリサーバーを分ける（アプリサーバーではQClusterを動かさない。§6.1） | 複数台構成のとき（任意） |
| 4 | Dockerのuserns-remapまたはrootless Dockerで、コンテナ内のrootをホストのrootにしない | MVP |
| 5 | Sandboxの実行環境をgVisor（runsc）にする。文書処理（§7.6のPythonライブラリ）が問題なく、遅すぎずに動くことを確かめて既定にした（下記）。gVisorを入れられない環境だけ、設定でruncにできる | MVP（0.25で既定） |
| 6 | Workerサーバー用に権限を絞ったDBロールを使う | 必要になった時点 |

**gVisorの評価（0.25）**：gVisor 20261005.0（systrap）で、amd64・arm64のUbuntu（GitHub Actions）と手元のarm64で確かめた。

- 契約テスト（制限、補助コマンド、代表的なコマンド）は、runcと同じくすべて通る。違うのは見え方だけで、`df` のファイルシステム名が `none` になり、Sandboxの中からcgroupのファイルは見えない（CPUの数とメモリの量は上限のとおりに見える）。LauncherとSandboxのTool（ジョブ、停止、Workspaceの取り出し・戻し）も、userns-remapと併せて動く。gVisor自体も再マップしたuidで動き、隔離が2重になる。
- 所要時間（`sandbox/benchmarks/docs.py`。4 CPUのrunner）：amd64では多くの作業がruncの1.1〜1.4倍、遅いもので1.7〜2.3倍（matplotlibでの20ページのPDFの生成 3.3→5.6秒、5000ファイルのrg 0.16→0.38秒、tar 0.18→0.32秒）。arm64では1.2〜1.5倍、遅いもので2〜2.7倍（同じPDFの生成 3.1→7.1秒）。コマンド1回の往復は0.1秒から0.14〜0.15秒、Sandboxの起動は0.2秒から0.3秒になる。ファイルとシステムコールの多い処理ほど遅くなるが、文書処理の1回の作業は数秒に収まり、LLMの応答を待つ時間に比べて小さいので、既定にする。
- **プロセス数**：gVisorでは、Sandboxの中のプロセスごとにホストのプロセス（systrapのstub）が増え、gVisor自体も30ほど使う。スレッドは増えない。ホストの上限に当たると、forkが失敗するのでなく、gVisorが止まりSandboxごと失われる。Launcherは、Runtime Profileの「プロセス数の上限」（Sandboxの中のプロセス数）を、ホストの上限（×2＋64）に換算して渡す。なお、`ulimit -u` はgVisorの中では効かない。
- **メモリの上限**：上限を超えると、ホストのOOM killerがgVisor自体を選び、Sandboxごと止まることがある（試験では半分ほど。runcでは超えたコマンドだけが止まる）。Sandboxを失ったAttemptは、最後のCheckpointから別のAttemptでやり直す（§6.3）。Launcherがコンテナの状態でメモリの超過を見分け、次のAttemptでエージェントに上限と減らし方を知らせ、繰り返して失敗したときは利用者にもその理由を示す（harness.md §11.1）。

### 7.3 Sandbox Launcher

Docker操作はLauncherへ集約する。MVPではRunnerの実装モジュールとして開始できるが、任意のDocker APIをエージェントへ公開しない。Control PlaneのAPIコンテナにはDockerソケットを渡さない。

Launcherは承認済みimage digest、固定mount根、資源上限、container labelのみを受け付ける。Docker daemonへのアクセスは強いホスト権限を伴うため、将来はLauncherをWorkerホストの専用プロセスとして分離する。単純なDocker socket proxyだけで安全性を保証しない。

**Runtime Profileの決め方**：Runtime Profileは、SkillではなくRunの単位で決める。1つのRunで複数のSkillを読み込み、親のSandboxは1つなので、Skillごとに持つと、どれを使うか決まらず、Sandboxを起動した後に読み込んだSkillのために実行環境を替えることもできないため。

- 基盤管理者がRuntime Profileを登録し、既定を1つ決める。Runは、始めるときに、既定のRuntime Profileのその時点の版をManifestに固定する。Sandboxは最初にSandboxのToolが呼ばれた時点で起動し、固定した版を使う（コマンドを使わない短い応答では、コンテナの起動を待たない）。
- エージェントの作業（ファイルの読み書き・コマンド）はほとんどがSandboxの中で動くので、Sandboxを使わない会話は基本的にない。既定のRuntime Profileがなければ、Runを始めず、利用者に理由（基盤管理者に登録を頼むこと）を返す。コマンドの要らないSkill（§3.4）も、同じRunの中でSandboxのToolを呼ばないだけにする。
- Runの途中やWAITING_USERからの再開・再試行、サブエージェントでも、固定した版を使う。新しい版を登録したり既定を替えたりしても、始まっているRunは替わらない。
- Skillは実行環境を指定しない。Sandboxは、SandboxのToolが呼ばれたときに起動する。読み込むSkillがいくつあっても、親のSandboxは1つ（サブエージェントは同じ版で別のSandboxを持つ）。
- 用途の違うイメージ（GPU、大きい分析ライブラリ等）が要るようになったら、Runを始めるときの指定（Task Definition等）で選べるようにする。Skillには持たせない。
- 登録のときは、レジストリのAPI（HTTPS）でimage indexとplatformごとのmanifest・configを読み、digest、対応platform、契約番号のラベル（`org.yoriki.sandbox-contract`）を確かめる。読んだ内容はSHA-256がdigestと一致することを確かめ、indexに書かれたplatformとconfigのplatformが違うもの、platformごとに契約番号やPythonの版が違うものは断る。Runnerが対応しない契約番号のイメージは登録させない。apiのコンテナにDockerのソケットを渡さないので、登録の確認にDockerは使わない。実際にpullできるかは、Sandboxを起動するとき（WorkerのLauncher）に分かる。
- 単一のmanifest（platformが1つ）のイメージも登録できる。そのplatformのWorkerでだけ使え、ほかのplatformのWorkerのLauncherは起動を断る。公開するイメージはmulti-platformのindexにする（§10.1）。
- 登録の確認で接続するのは、許可したレジストリ（設定 `YORIKI_SANDBOX_REGISTRIES`。既定はDocker Hub）と、その認証先・配信先だけにする。管理画面から指定できる接続先なので、内部のネットワークへの要求に使わせないよう、どの要求（リダイレクトの先も）でもHTTPSと、名前解決した先が公開のアドレスであることを確かめ、確かめたアドレスに接続を固定する（TLSの証明書は元のホスト名で確かめる。確かめた後にDNSの応答が替わっても内部へつながない）。tokenを取る間は、リダイレクトの先も許可した認証先に限る。応答の大きさ、要求の数、platformの数、確認にかける時間にも上限を設ける。

### 7.4 成果物の回収

回収はコンテナ内の書込みを停止した後に実施する。通常ファイルだけを対象にし、symlink、特殊ファイル、許可外パスを拒否する。ファイル数は上限（`MAX_OUTPUT_FILES`）まで回収し、業務結果が指すファイルを回収できなければ完了にしない。総量はoutputのtmpfsの大きさで制限する。外部から取得したsnapshotやarchiveを復元するときもパストラバーサルと展開量を検証する。

Artifact Storeへ保存後、hashとサイズを記録し、その参照をDBへ確定する。保存に失敗したRunはCOMPLETEDにしない。回収は親のAttemptを終えるたび（確認待ち・完了・停止・失敗）に、Workspace snapshotと同じtarから行う（答える人がいないRunではsnapshotを作らず、`/workspace/output` だけを取り出して回収する。サブエージェントの `output` は成果物にせず、返すファイルとして親へ渡す。harness.md §10.11）。隠しファイルと、会話の同じパスの最新の成果物と中身が同じファイルは回収し直さない。作り直したファイルは新しいArtifactにし、前の版も残す。成果物の取得権限はRunの結果を見られる人（authorization.md §7.1。実行したときの範囲と部門で判定する）に基づき、HTML等の生成物をアプリと同じoriginで無条件に実行しない。

### 7.5 コマンドとPythonの実行ループ

エージェントへshell、read、write、edit等のToolを提供し（Toolの一覧と仕様は harness.md §7）、LLMがコマンドを選択し、結果を読み、コードを修正して再実行できるようにする。社員は自然言語で依頼し、必要な操作はRunnerがSandboxへ渡す。この機能は特定の対話型CLI製品を内側で起動することを必須としない。

```python
# エージェントが呼ぶToolの概念例
shell(
    command="/workspace/env/bin/python /workspace/work/process.py",
    workdir="/workspace/work",
    timeout_seconds=120,
)
```

コマンドは常駐のシェルを持たず、呼出しごとに新しいbashを `docker exec` で起動して実行する（harness.md §8）。作業ディレクトリは呼出しごとの `workdir` で指定し（既定は `/workspace/work`。Runの状態として持ち越さない）、コマンドの中の `cd`・`export` は次の呼出しへ残らない。サーバーは作業ディレクトリ、環境変数、timeout、出力サイズを検証し、上限を強制する。標準入力を閉じた非対話実行とする。戻り値はexit code、上限付きの出力、打切り有無、退避した全体の場所とする。取消では該当process groupを停止し、親もジョブも動いていなければコンテナを片付ける。

timeoutまでに終わらないコマンドは止めずにバックグラウンドのジョブへ移し、job IDを返して出力の取得・停止を行う（初めからバックグラウンドで始めることもできる）。ジョブは親が話し終えた後も確認待ちの間も動き続け、その間も利用者は会話を続けられる。終わったら親を起こす（確認待ちの間は起こさず、回答のときに渡す。§5.3）。時間の上限を置き、超えたら止めて親に知らせる（値はRuntime Profileで変えられる）。止めてよいものは、LLMが積極的に止める判断をする（説明文でそう促す。サーバーのようなコマンドも、この判断で止める）。シェルの状態とprocessはAttemptに属し、別Workerへの再開で引き継がない。

例えばExcelの名寄せでは、列確認、必要ライブラリの追加、スクリプト生成、実行、エラー修正、件数等の確認、outputへの保存を行う。生成スクリプトはRun内の作業ファイルとして扱い、他のRunの共通Toolへ自動登録しない。再利用したい手順はSkillとして明示的に保存する。

### 7.6 Pythonライブラリの追加

頻出ライブラリは共通イメージへ同梱する。追加が必要な場合は`install_python_packages`という管理Toolを呼び、管理側で取得してRun専用のPython環境へ導入する。Sandboxのネットワークは終始無効のままにする。

```python
# versionを省くと、カタログの範囲で取得できる最新の版を選び、結果を固定して返す
install_python_packages(packages=[{"name": "rapidfuzz"}])
```

**カタログ**：追加してよいpackageは、基盤管理者が管理画面（`/manage/python_packages`。authorization.md §7.3）でカタログ（PythonPackage）に登録する。項目は名前（PEP 503で正規化する）、許す版の範囲（PEP 440のspecifier。空ならどの版も）、メモ、停止。モデルが直接頼めるのは、登録していて停止していないpackageの、範囲の中の版だけ。推移依存は、登録したpackageの依存として許す（全件に下の検証をかける）。登録のないpackageや範囲の外の版は、取得せずにTool結果のエラーで返し、基盤管理者にカタログへの登録を頼むよう伝える（Runは失敗にしない）。カタログはすべての実行コードを承認済みに限る仕組みではなく、管理された取得の範囲を決めるもの（下の最後の段落）。

**取得**：

1. Runnerが、要求の形（1回に10件まで。名前と任意の版）、カタログ、Runの状態を確かめる。
2. 取得用の短命のコンテナで、wheelを依存関係ごと取得する。イメージはそのRunのRuntime Profileの版のもの（Workerのplatformのmanifest）で、Python・ABI・platformはSandboxと同じになる。添付・社内資料・LLMキー・Secretを持たない（mountなし。渡すのは、正規化したpackageの指定、会話の今の追加のlock、indexのURLだけ）。ネットワークはDockerの既定のbridgeで外へ出られるが、Sandboxと同じく読取り専用のrootfs・非root・capabilityなし・資源の上限で動かす。
3. コンテナの中では、Sandboxと同じ薄い仮想環境に会話のそれまでの追加の版を制約として置き、`pip install --dry-run --report --only-binary=:all:` で足りないものだけを解決してから、決まった版のwheelを取得する。モデルが渡せるのは名前と版だけなので、任意URL・Git・editableの指定はできない。ソース配布は取得しない（`--only-binary=:all:`）。依存に直接URLを書いたもの（PEP 508の `name @ URL`）は、解決の結果で見つけて断る。pipは解決の途中でそのURLを読みに行くので、取得用のコンテナからの通信を完全には防げない（PyPIはこの依存を持つpackageを受け付けないので、起きうるのは導入先が管理する社内のミラーだけ。割り切る）。イメージに入っているpackageより新しい版が要るときは、追加の環境に新しい版を入れて上書きしてよい（追加の環境が先に読まれる。イメージのPythonで動く補助コマンドには影響しない。イメージ自体も定期的に更新する。§10.1）。
4. Runnerが、取得した全件を確かめ直す：wheelであること、tagがSandboxのPython・ABI・platformに合うこと、件数（依存を含めて100件まで）と合計の大きさ（500MBまで）、直接頼んだものがカタログの範囲の中であること。取得は5分で止める。上限はどれも定数。
5. wheelを内容のSHA-256でBlobObjectとして保存先へ置き（同じwheelは使い回す）、exact versionとSHA-256を含む完全なlockをPackageBundleとして記録する。hashの一致は同じ内容であることを示すだけで、安全性の判定には使わない。
6. Sandboxへ入れる（下の「導入」）。成功したら会話の新しいEnvironment Revisionを確定し、追加した全packageと版、すでに入っていたものをTool結果で返す。

取得環境にはRun本文を渡さない。indexのURL（`YORIKI_PYTHON_PACKAGE_INDEX_URL`、既定はPyPI。社内のミラーに変えられる。deployment.md §5）はユーザーやLLMから上書きできない。依存関係の解析・インストールをWeb APIプロセスやWorkerのプロセスの中で直接実行しない。取得はLLMの呼出しではないので、予算（§9）には計上しない。

**導入**：頻出ライブラリは、イメージのビルド時に、全依存の固定版とhashを含むlock（`requirements.lock`）からイメージのPythonへ入れる。rootfsは読取り専用なので、Sandboxの中からは変えられない。Run専用の仮想環境 `/workspace/env` は、このPythonの上に `--system-site-packages` で作る薄い環境で（数十KB、作るのは一瞬）、追加したpackageだけを持つ。追加したpackageはイメージの版より先に読まれる。頻出ライブラリをRunごとにコピー・インストールしないので、起動が速く、tmpfsのメモリも使わない。

基底のsite-packagesはimage digestとlockで固定されているので、共有しても再現性は保てる。環境はimage digestと追加したpackageのlockで表す（§7.7のEnvironment Revision）。追加は、Launcherがwheelとlockをコンテナの中の `/tmp` へ写し（動いているSandboxにはmountを足せないので、途中の追加も起動時の入れ直しも同じ方法にする。`/tmp` に収まるように分けて写す）、pipのローカル取得とhash検証で入れ、写したものを消す。[pip install](https://pip.pypa.io/en/stable/cli/pip_install/)と[Secure installs](https://pip.pypa.io/en/stable/topics/secure-installs/)を参照。

```bash
/workspace/env/bin/python -m pip install \
  --no-index \
  --find-links=/tmp/yoriki-packages/wheels \
  --only-binary=:all: \
  --require-hashes \
  --no-deps \
  -r /tmp/yoriki-packages/requirements.lock
```

入れたpackageの大きさは `/workspace/env` のtmpfs（Runtime Profileの `env_mb`）に収まる範囲に限る。収まらなければ失敗として返し、Runtime Profileの更新対象にする。Run間でRW共有しない。入れている間はほかのToolを動かさず（並列にしない）、失敗したら環境を前のrevisionに戻してから返し、半端なインストール状態で業務処理を継続しない。

**引き継ぎ**：追加したpackageは、ワークスペースと同じく会話で引き継ぐ。会話は今のEnvironment Revisionを持ち、Sandboxを起動するたび（同じ会話の次のRun、新しいAttempt、サブエージェント）に、そのrevisionの全wheelを入れ直す（仮想環境はsnapshotに入れない。§5.4）。Attemptは使ったrevisionを記録する。サブエージェントは親のその時点のrevisionで始め、子が追加したものは子の環境にだけ入れて会話の環境は変えない（子が返すのはテキストとファイルだけ。harness.md §10.11）。タスクの実行は実行ごとの会話なので、追加のない環境から始める。Skill・タスクで使うpackageを前もって宣言する仕組みはまだない。

Runtime Profileの版やWorkerのplatformが会話のrevisionと違うとき（次のRunで既定の版が変わった、別のarchitectureのWorkerが受けた等）は、直接頼んだpackageを同じ版で新しい条件向けに取り直し、新しいrevisionにする（取得と検証は上と同じ）。取り直せなかったものは入れずに続け、入っていないpackageをモデルに知らせる。

対応wheelがない場合やOSライブラリが必要な場合は、理由を返してRuntime Profileの更新対象にする。OS側のCLIが必要な場合はイメージのビルド時に追加し、Sandbox内のaptやsudoを前提としない。

Sandboxのイメージは1つ（`yoriki-sandbox-docs`）にし、文書処理を一通り動かせるようにする。軽いイメージと文書用のイメージには分けない。「一通り動く」とは、`SKILL.md` の形の外部のSkill（docx・pptx・xlsx・pdf等）が使う道具もこの1つに入っているという意味で、各道具はSkillで使う最低限にする。外部のSkillはイメージにもYorikiにも同梱せず、導入先が公開されているものを取り込むかを判断する（取り込みの仕様はいったん検討の外）。

| 種類 | 入れるもの |
|---|---|
| Python | pypdf・pdfplumber（PDF）、openpyxl（Excel）、python-docx（Word）、python-pptx（PowerPoint）、pandas（表）、markitdown（文書からMarkdown）、defusedxml・reportlab（公開されているSkillのスクリプトが使う）等 |
| LibreOffice | ヘッドレスで、Writer・Calc・Impressの変換と計算に要るものだけ |
| Node.js | 本体（mise.tomlの版）と、Skillが使うパッケージ（`docx`、`pptxgenjs`、`react`、`react-dom`、`react-icons`、`sharp`） |
| 変換の道具 | pandoc、poppler-utils（`pdftoppm`） |
| フォント | Noto Sans CJKとNoto Serif CJKの、RegularとBold（`fonts-noto-cjk`）。アラビア文字、絵文字、タイ文字等のほかの文字は入れない |

Sandboxにネットワークがないこと、rootfsが読取り専用であることは変えない。`npm install` はできないので、Node.jsのパッケージもPythonと同じく、版とhashを固定したlockからイメージに入れる。置き場所はイメージのルートの `/node_modules` にする。Nodeは親のディレクトリを順に探すので、`/workspace/work` 等のどこのスクリプトからも、`require` でも `import` でも読める（`NODE_PATH` は `import` に効かないので使わない）。

PDFへの変換はデザインの確認に使う。きれいなPDFは利用者が手元で作る。fontconfigで、`sans` はNoto Sans CJK JP、`serif` はNoto Serif CJK JP、`monospace` はNoto Sans Mono CJK JPへ向け、メイリオ、游ゴシック、MSゴシック、Arial、Calibri等はSansへ、MS明朝、Times New Roman等はSerifへ向ける。文書の言語の指定が中国語や韓国語なら、そちらの字形を優先する。元のフォントと文字の幅が違うので、改行やレイアウトはずれることがある。設定がないと、LibreOfficeの依存で入るDejaVuが総称になり、日本語は香港の字形（Noto Sans CJK HK）で埋め込まれる。

LibreOfficeは、ふつうの `soffice --headless` で動かす。設定（プロファイル）は既定の `$HOME/.config/libreoffice`（`/workspace/work/.home` の下）に置き、ワークスペースと一緒に保存する（数百KB）。公開されているSkillには、このパスにマクロを置いて表計算を再計算するものがあるため、別の場所へは向けない。信頼しない文書を開くので、文書のマクロは動かさない。イメージの設定（`share/registry` のxcd）で、マクロのセキュリティを「非常に高」にし、信頼する場所を置かず、どちらもユーザーのプロファイルからは変えられないように固定する。エージェントがプロファイルに置くマクロ（アプリケーションのマクロ）は止めない。Sandboxではもともと任意のコードを動かせるので、止めても守れるものはない。外部への参照（リンクした画像・データ等）は、Sandboxにネットワークがないので読まれない。

LibreOfficeとNode.jsの資源は、Runtime Profileの初期値（メモリ2GB、プロセス数256）で足りる（数式つき5万行の表の再計算、400ページのWordのPDF化、画像つき40枚のスライドのPDF化と画像化で、メモリは最大365MB、プロセス数は最大18だった）。

OSSとして公開のDocker Hubに置くので、ライセンスはMIT・BSD・Apache等のものを優先し、それ以外（LibreOfficeのMPL、pandoc・poppler-utilsのGPL、`sharp` が同梱するlibvipsのLGPL、NotoのOFL、`react-icons` の一部のアイコンのCC BY・CC BY-SA等）は、Docker Hubへ配布する前に配布してよいかを確かめる。AGPL等のものも入れる前に確認する。PowerPoint・Wordの画像やPDFのプレビューはLibreOfficeで作れるようになるが、画面の機能としてはまだ作らない（§3.9）。

任意コードを実行できるSandboxでは、エージェントがPythonファイルを自作・importすること自体は可能である。packageカタログは管理された取得・復元の範囲を定めるものであり、すべての実行コードを承認済みに限定する仕組みではない。隔離の強制は引き続きOS・コンテナ側で行う。

### 7.7 環境の保持と分散再開

実行時に使ったimage digest、OS/architecture、Python ABI、追加したpackageのversion・hash、wheelの保存参照をEnvironment Revisionへ残す（イメージの中のpackageはimage digestで決まる）。環境追加時は新しいrevisionを作って会話の今のrevisionにし、Attemptに使ったrevisionを記録する（§7.6）。

別WorkerではWorkspace Persistence AdapterがManifestとCheckpointを読み、Storage Backendから作業ファイルを取得し、会話のrevisionから追加の環境を入れ直す。別architectureのWorkerやRuntime Profileの別の版では、直接頼んだpackageを同じ版で新しい環境条件向けに取り直して検証する（§7.6）。Dockerのmulti-platform imageを使う場合も、image indexのdigestと選択したplatform manifestのdigestを記録する。

wheelは公開indexから再取得できることだけに依存せず、会話が残っている間は内容hashにより保管する。入れ直すときに、直接頼んだpackageがカタログで停止・削除されていたら、そのpackage（とそれだけが必要とした依存）は入れずに続け、入っていないことをモデルに知らせる（Runは止めない）。

### 7.8 Storage Backendによるファイル保存

Artifact Storeは論理的な保存サービスの名称とし、実装をArtifact ServiceとStorage Backendに分ける。Artifact Serviceは所有者・権限・版・参照を管理し、Storage Backendはファイルbytesを扱う。サーバー設定でBackendを切り替えても、Skill、Run、会話は同じArtifact IDを使う。

| 保存対象 | 管理情報 | bytesの保存先 |
|---|---|---|
| 会話添付・成果物・Toolログのファイル | ArtifactとRun等の関連 | 選択したStorage Backend |
| Skill資料・マスター・テンプレートと編集候補 | ResourceVersion、Draft、Artifact参照 | 同上 |
| Workspace snapshotの構成ファイル | WorkspaceSnapshotとファイルManifest | 同上。必要ならセットアップで別Backendを指定 |
| 追加依存のwheel・lock・プレビュー等 | PackageBundle、EnvironmentRevision、Artifact参照 | 同上 |
| 会話、Skill本文、権限、Run、配信履歴 | PostgreSQL | DB。Storage Pluginの差替え対象に含めない |
| 実行中のwork・output・仮想環境 | AttemptとWorkspace管理情報 | コンテナの中のtmpfs。Workerを手放す前に永続化 |
| サブエージェントへ渡すワークスペースのコピー | Subagent | 選択したStorage Backendに一時的に置き、子が終わったら消す |

Storage Backendの契約は、validate_config、healthcheck、put_immutable、open_read、stat、delete、list_keysとする。put_immutableは新しいobject keyへ保存し、保存参照・サイズ・SHA-256を返す。同じ操作の再送は同じ内容として確認でき、既存の別内容を上書きしない。Backend固有のETag等を、基盤で計算する内容hashの代わりにはしない。list_keysはprefixの下のkeyを返し、清掃でDBに記録のないobjectを探すのにだけ使う（§8）。

署名付きURL、サーバー内コピー、multipart等はcapabilitiesとして宣言する任意機能とする。業務コードはローカルの絶対pathやfilesystemのrename、ディレクトリ一覧を必須としない。Django Storageを実装内部で使えるが、権限・不変性・snapshot整合性はArtifact Serviceが保証する。ローカルpathを提供しないStorageもあるため、共通処理はstream／論理参照を使う。

Artifactは不変のBlobObjectを参照し、BlobLocationにbackend_id、設定世代、object key、必要なprovider version IDを記録する。bucket名やhost root、資格情報は基盤設定へ置く。object keyはサーバーが生成し、ユーザーのファイル名を直接pathにしない。論理的なResource Versionと、S3等の物理的なversion IDは別に管理する。

保存は先にbytesの書込みとサイズ・hash検証を完了し、その後にDBのArtifact参照を確定する。ファイルとDBを一つの分散transactionとはみなさない。途中失敗は未確定objectとして回収し、DBが未保存ファイルを参照する状態を作らない。公開中の原本を上書きせず、新しい版は新しいBlobObjectを指す。

Local Backendは管理専用rootと永続volumeを使い、権限付きAPIを介して読み書きする。書込み完了前のファイルを公開せず、root外参照やsymlinkを拒否する。S3 Backendは非公開bucketと必要なprefixに限定した権限を使う。資格情報はControl Plane等の信頼された管理処理だけへ渡し、Sandboxには渡さない。S3互換製品は同一動作を仮定せず、利用するAPI・署名・保存契約を個別に検証する。

外部へ渡すArtifactの取得URLはArtifact Serviceが発行する。外へ渡すのはいつもtoken付き取得APIで、S3では取得のたびにAPIが確かめた後、ごく短い期限の署名付きURLへリダイレクトする。長い期限の署名付きURLを直接外へ渡さない（有効期間中に再利用され、出口の停止や権限の取り消しで失効させられないため）。S3の資格情報の期限でURLが指定期限より早く無効になる場合もあるため、有効期限は実際の取得可能期間として扱う。Skillのマスターやsnapshotへ外部配信用URLを自動発行しない。

### 7.9 Workspaceの永続化・退避・復元

実行中のWorkspaceと保存済みsnapshotを分離する。初期のworkspace.file_snapshot Adapterは、管理側で作業ファイルとManifestを保存する。S3を選んでもコマンドはWorkerのローカルfilesystemで実行し、S3をそのまま作業ディレクトリとしてmountすることを前提にしない。

Workspace Persistence Adapterの契約は、capture、verify、restore、releaseとする。captureは書込み停止・静止を確認したWorkspaceと固定Manifestからsnapshotを作り、Storage Backendに保存した不変ファイル参照を返す。restoreは対象Workerの新しいAttempt専用領域へ復元する。releaseは確定済みsnapshotを確認してローカル領域を解放する。永続snapshotの物理削除は保持管理側が行う。

WorkspaceSnapshotにはsnapshot_id、schema_version、Adapter ID・実装版・設定版、Run／Attempt／Checkpoint、保存時刻、ファイル一覧・相対path・hash・Artifact参照、Environment Revisionを持たせる。通常はworkとoutputの必要内容を保存し、inputとmasterは固定Resource Versionから再取得する。envはimage digestと、追加したpackageのlock・保管wheelから再構築する。メモリ、実行中process、接続、開いたファイルハンドルは保存しない。

退避のタイミングは、Workerを手放す前（親もジョブも動かなくなったとき）とする。Attemptの始めに最新のsnapshotを展開し、残すのは確定した2世代とする（新しいものが使えないときに、生きている中で最新のものへ戻すため）。同じ会話の次のRunは、Runを問わずagentセッションの最新のsnapshotから始める（Sandboxを使わずに終わったRunがあっても、前のsnapshotがそのまま最新になる）。容量はセットアップの既定値と業務ポリシーで制限する。保存失敗を黙って省略しない。

**保存基準**：保存するかは、agentセッションに答える人がいて、後から続きがあるかで決める（`Run.is_interactive`）。

| agentセッション | 答える人 | ワークスペース |
|---|---|---|
| 会話 | いる | 保存する |
| 修正チャット（中で動かすタスクのRunと編集のRun） | いる | 保存する。タスクを動かすたびに空で作り直し、動き終えたものは続く編集のRunが引き継ぐ（§11.11） |
| 対話先を持つタスク（対話Bindingを入れるとき） | いる | 保存する |
| Webhook・手動実行・チャットから起動したタスクの実行 | いない | 保存しない。途中で待たず、続きもない。コンテナを片付ける前に `/workspace/output` を成果物として回収して確定し、ワークスペースは消す。別のときの実行へも引き継がない |
| Draftの評価のケース | いない | 保存しない。扱いはタスクの実行と同じ |

保存するagentセッションで、いつ保存するかは親の動き方で決める。サブエージェントのワークスペースは親のコピーで、保存しない（§8）。

| 親の動き方 | 保存 |
|---|---|
| Workerを手放す確認待ち（ジョブが動いていない）・完了 | 保存する。できなければ別のAttemptでやり直す |
| 停止・失敗 | できれば保存する。できなくても停止を優先する（回答期限切れでは保存しない。§5.3） |
| Attemptの上限で新しいAttemptへ移る（harness.md §4.4） | ジョブを止めて保存する。答える人がいないRunでも、次のAttemptが続きから動けるよう保存し、Runが終わるときに消す |
| Workerのdrainで手放す（deployment.md §6） | ジョブがなくなった区切りで保存する。答える人がいないRunでも、解除の後に続きから動けるよう保存し、Runが終わるときに消す（Attemptの上限と同じ） |
| ジョブが動いていてWorkerを手放さない待ち | 保存しない。全部止まってWorkerを手放すときに保存する（§5.3） |
| サブエージェントだけを待ってWorkerを手放す（裏の作業の待ちで、ジョブが動いていない） | 保存する。答える人がいないRunでも、子が終わって親が続きから動けるよう保存し、Runが終わるときに消す（Attemptの上限と同じ） |
| Sandboxを起動していないAttempt | 保存しない。前のsnapshotがそのまま最新 |
| Sandboxの障害、Workerの喪失 | 保存できない。最後に確定した世代まで戻り、失われたことをエージェントに知らせる |

答える人がいないRunでWorkerが落ちたら、作業ファイルは最初からやり直す（文脈はRunEventに残る）。

snapshot本体を保存先から全部読み戻してhashと大きさを確かめ、Manifest・環境参照が利用可能であることをverifyした後、対応CheckpointをDBで確定する（確かめられなければ確定せず、古いものも消さない。確定した後に、1つ前より古いものを回収する）。保存先で後から壊れることは、初期は考えない（戻すときに中身のhashは確かめない）。Workerを手放す前の保存が済むまでWorkspaceを解放しない。保存障害は上限付きで再試行し、できなければ失敗にする。取消要求やWorker障害では最新の退避ができない場合があるため、停止を優先し、最後に確定したCheckpointと未保存範囲を記録する。

snapshotは添付・成果物と同じStorage Backend（§7.8）に置く。S3等の共有の保存先なら、別のWorkerでも同じsnapshotから戻せる。

再開は元snapshotを変更せず、新しいAttempt専用領域への復元から始める。対応するformat・Adapter・image・platformを検証する。保存先の一時的な読取りの失敗はAttemptの障害として再試行する（読めないまま古い世代や空で続けて上書きしない）。最新のsnapshotがこのWorkerに見つからない場合（Workerのローカルディスクに保存したsnapshotを、別のWorkerで再開した等）は、1つ前の世代から戻し、どの世代もなければ、再開を止めずに空のWorkspaceで続ける。どちらも、そのことと、作り直す必要があることをエージェントに知らせ、作業環境が失われて作り直すことを利用者へ伝えさせる。会話を止めるより、利用者とエージェントが状況を見て続けられる方がよいため。snapshotやarchiveの相対path、ファイル数、展開量、hashを検証し、外部から埋め込まれた絶対path、symlink、特殊ファイルを展開しない。

ワークスペースはagentセッションに1つで、同時に動く親は1つなので、可変のものを2つのプロセスで共有しない（サブエージェントはコピーの上で動く）。別タスクへの暗黙の状態持越しを避け、継続的に共有する知識やファイルはSkill／Resourceの公開操作で管理する。Workerが失われても、確定済みsnapshotと環境定義から他Workerへ復元できる。

将来はvolume snapshot等を別Adapterとして追加できる。ただし、必要なWorker能力・移動可能範囲・保存形式・復元保証を宣言し、file_snapshotと同じように任意ホストへ移せると仮定しない。プラグイン化するのは保存・復元方式であり、Sandboxの隔離を省略する仕組みにはしない。

### 7.10 保存先の変更とデータ移行

セットアップ時の切替は、新規保存の既定Backendを選ぶ操作である。既定値を変更しても過去のbytesは移動せず、既存ArtifactとsnapshotはBlobLocationに記録した旧Backendから読む。backend_idを同じまま別bucket・別rootへ付け替えない。物理保存先が変わる場合は新しいbackend_id／設定世代を登録する。資格情報のローテーションは同じ物理位置に対して行える。

既存データを移行する場合は、対象一覧の確定、移行先へのコピー、サイズ・hash検証、新BlobLocationの登録、読み取り先参照の切替、旧コピー保持の順とする。論理Artifact ID・Resource Version・snapshot内容は維持する。並行書込み中のデータは別途追随させ、cutover時に書込みを止めるか移行済み集合を確定する。コピー中の失敗では旧参照を使い続ける。

旧Backend・Adapterは、未移行ファイル、進行中Run、未配信Delivery、再開可能snapshot、発行済みURL、バックアップからの復旧に必要な参照がなくなるまで維持する。旧objectの削除は保持・rollback期間の後に行う。Storage設定の変更を、既存データの自動移行やバックアップ完了と同一視しない。

## 8 清掃と保持期間

清掃はエージェントの指示に依存せず、管理側が実行する。定期実行はQ2のScheduleでQClusterに登録し、同じ処理を管理コマンドとしても実行できるようにして、QCluster停止中でも回収できるようにする（backend-conventions.md §8.1）。ただし、Workerのホストごとにあるもの（Sandboxのコンテナ、作業領域）は、Q2のScheduleがクラスタのどれか1台でしか動かないので、管理コマンドを各ホストのcronから動かす（deployment.md §7）。

| 対象 | 初期案 | 条件 |
|---|---|---|
| 会話・修正チャットのワークスペース（snapshot） | 保存期限（管理画面の「基盤の設定」。初期値30日。空なら自動では消さない）を過ぎたら自動で消す。アーカイブ・削除でも消す | 期限は会話の最後のRunが終わった時から数える。動いている間・確認待ちの間は消さない |
| Webhook・手動実行・チャットから起動したタスクの実行のワークスペース | 完了・異常停止・停止で消す | 成果物を回収した後 |
| Draftの評価のワークスペース | 評価のケースが終わったら消す | 結果を記録した後 |
| サブエージェントのワークスペース | 終わったら消す | 返すテキストとファイルを記録した後 |
| 添付と成果物 | 自動では消さない。明示的に消したとき（個別の削除、agentセッションの物理削除）だけ実体を消す | 論理削除では残す |
| 送らなかった添付（アップロードしたが、メッセージで送らなかったもの） | アップロードから7日で消す（`cleanup_objects`） | 日数は固定。会話の行ロックの中で、送っていないことを確かめ直してから消す |
| Connectorの結果 | 添付と同じ。取得したagentセッション（会話・タスクの実行）にだけ残し、個別の保持期限を持たない。同じ会話の次の依頼でも `/workspace/input/connectors/` に置く（修正チャットで動かすタスクのRunは、Runの単位。§11.11） | ほかのagentセッションへ引き継がない |
| 入力（値の項目、ファイル、入口の本文） | 添付と同じ。agentセッションと寿命を揃え、個別の保持期限を持たない | 受付で断った要求は残さない |
| 履歴（メッセージ、作業の記録、Runの記録、業務結果、配信の状態） | 自動では消さない。agentセッションの物理削除で消す | ファイルとは別にDBに持つ。タスクのRunの会話も同じ（Webhook・スケジュールから動くものも、論理削除と物理削除で消す） |
| Draftの評価のRunの会話（会話・Runの記録・添付） | 評価が終わってから90日で物理削除する（`cleanup_evaluation_sessions`） | 日数は固定。評価の結果の行（画面に出す内容を写してある）は残し、Runへの参照を空にする。利用者が消す操作はない |
| 画面の通知 | 作ってから90日で消す（`cleanup_notifications`） | 日数は固定。既読・未読を問わない。指していたRun・受付は消さない |
| 監査ログ | agentセッションの操作と独立に残す | 物理削除でも消さない |
| Run専用仮想環境 | Workspace終了時に削除 | 依存lockとwheelで復元可能 |
| 参照中のwheelと環境定義 | 対象Runの再開期限まで保持 | cache清掃から除外する |
| 環境の版（Environment Revision） | 自動では消さない。agentセッションの物理削除で消す | 会話の最新の版は再開に要り、古い版はAttemptが使った環境の記録になる |
| どの環境の版からも参照されないwheel | 最後に使ってから1日で消す（`cleanup_objects`） | インストールの失敗や物理削除で参照がなくなったもの。日数は固定。取得してから環境の版を記録するまでの間に消さないよう、使い回すたびに最後に使った日時を更新する |
| Skill公開版と変更履歴 | Runからの参照と業務の保持方針に従う | 作業用Workspaceの清掃では削除しない |
| Skillの現行ファイル | 公開版から参照されている間は保持 | 元のチャット添付の期限に連動させない |
| Skillファイルの旧版と候補 | 切戻し・Run再開・Draftの保持条件に従う | 全参照がなくなり保持期限を満たしたものだけ回収 |
| どこからも参照されない資料の版（公開せずに捨てたDraftの資料等） | 作ってから1日で消す（`cleanup_objects`）。版がなくなった資料も消す | 公開版・Draft・評価・評価ケースのどれからも参照されないもの。日数は固定。版の番号は資料が最後に付けた番号から続け、消した版の番号を別の原本に使わない |
| 配信対象の成果物 | 明示的に消しても、再送期限と有効な取得URLの期限までは実体を残す | その後の再送では `url` を空にする（§4.4） |
| Trigger受付キーと配信履歴（配信・配信の試行・ファイルの取得用URL・取得の記録） | 履歴と同じく自動では消さない。agentセッションの物理削除で消す（入口の受付は行を残す。上記） | 経路を問わず重複実行と誤再送を防ぐ。取得の記録は、身に覚えのない取得に気づくためにRunの画面の配信の欄に出す |
| 外部スレッド対応と、Runに結び付いた返信受付記録 | 履歴と同じく自動では消さない | Worker清掃で削除せず、古い返信の誤再開を防ぐ。Runのスレッドの受信は、取り込まないもの（botの投稿、接続の停止中に受けたもの）もRunに結び付けて残す（読み直しの起点と重複の判定に使う。§4.6） |
| スケジュールの入口の受付の記録のうち、Runを持たないもの（始められなかった・停止中で動かさなかった・Runを物理削除した） | 受けてから30日で行を消す（`cleanup_trigger_receipts`）。その受付を指す画面の通知も一緒に消える | 日数は固定（基盤の設定にしない）。入口ごとの最新の1件は残す（同じ理由が続くときに通知を繰り返さないため）。Runを持つ受付は履歴と同じく自動では消さない。Webhookの受付は消さない |
| Runに結び付かなかった返信受付記録（照合できない・取り込まない） | 処理した時点で本文・表示名・ボタンの値を消し、受けてから30日で行を消す（`cleanup_channel_receipts`） | 日数は固定（基盤の設定にしない）。Yorikiと関係のないスレッドの返信の中身を残さない |
| 質問待ちのsnapshot | 回答されるか回答期限が切れるまで保持 | ワークスペースの保存期限より優先する |
| 移行中・移行後の旧保存先 | 移行検証・rollback・参照解消まで保持 | 新しい既定Backendへ変えただけでは削除しない |

agentセッションの操作と、消えるものは次のとおり。

| 操作 | 履歴・入力・成果物 | ワークスペース | 監査ログ |
|---|---|---|---|
| アーカイブ | 残す | 消す | 残す |
| 論理削除（利用者の削除の基本） | 利用者から見えない。実体は残す | 消す | 残す |
| 物理削除 | 消す | 消す | 残す |

アーカイブと削除は、まずagentセッションを停止し、親・ジョブ・サブエージェントが全部止まったことを確かめてからワークスペースを消す。論理削除した実行のまだ送っていない配信と再試行は取り消し、取得URLも使えなくするので、物理削除が待つのは、その取消がまだ反映されていない配信だけにする（下記）。修正チャットが参照している入力の実体も、参照が残っている間は消さない（§11.11）。アーカイブ・論理削除の操作は、会話と修正チャットの持ち主が行う。タスクの実行は、その実行のログを見られる人（実行したときの範囲を管理できる人。authorization.md §7.1）が論理削除する（アーカイブはない。修正チャットの中のタスクのRunは、修正チャットの削除で消す）。消した実行は、チャットから起動した人を含めて誰にも見せず（起動した会話のカードは削除されたことだけを出す）、まだ送っていない配信と再試行は取り消し、出口へ渡した取得URLも使えなくする（送った後の配信はそのまま）。Webhookの送り元が状態を確かめる口では、ない実行と同じく404を返す。どちらも操作した時点で会話の一覧から外し、停止を依頼する（ワークスペースを消すのは、上のとおり全部止まってから）。待っている次の依頼とまだ取り込んでいない発言は取り消し、止めたRunの後に始めない。アーカイブした会話は、アーカイブの一覧に出す（画面では会話の一覧と切り替える）。発言すると（修正チャットでタスクを動かしても）、アーカイブを解除して同じ会話のまま再開し、ワークスペースは空で作り直す。LLMには前のファイルがないことを伝える（新しいsnapshotを確定するまで、Sandboxを起動するたびに伝える）。保存期限で消えた会話も同じ。消すと決めた時点（アーカイブ・削除の操作）より前に始めたRunのsnapshotは、全部止まるのを待つ間も、消せずに行が残っても戻さない。操作は監査ログに記録する（アーカイブ・解除・削除）。

保存期限での削除は `cleanup_workspaces` が行う（1日1回のSchedule。同じ処理を管理コマンドでも動かせ、`--dry-run` は件数だけを出す）。対象は、戻せるsnapshotがあり、終わっていないRun（確認待ちを含む）がなく、最後のRunが終わってから保存期限の日数を過ぎた会話。会話の行をロックして条件を確かめ直してから、アーカイブと同じく「消すと決めた時点」を記録して実体を消す（会話はアーカイブせず、一覧に残る）。続きの依頼は空のワークスペースで始まり、その後のRunが終わると、また期限を数え始める。保存期限は基盤の設定（1行）に日数で持ち、1以上。空にすると自動では消さない（アーカイブ・削除では消す）。設定の変更は監査ログに残る。同じ処理で、消せずに残ったsnapshot（保存先の障害などで実体を消せなかったもの。アーカイブ・削除・保存期限で消すと決めたものと、答える人がいないRunのもの）も消し直す。

物理削除は、運用者が管理コマンド `purge_deleted_sessions --days N` で行う（Q2のScheduleでは定期に動かさない。消すと戻せないので、運用者が明示的に流す。`--days` は必須で1以上、`--dry-run` は消す件数とファイルの数・大きさだけを出す）。対象は、論理削除した会話・修正チャット・タスクの実行のうち、削除の操作からN日以上経ったもの（Skillの評価の会話は、利用者が消す操作がないので対象にしない。評価の会話は `cleanup_evaluation_sessions` が消す）。日数は `Conversation.workspace_discarded` から数える（削除の操作で必ずその日時になり、削除した会話は保存期限の清掃の対象にならないので、その後は変わらない。アーカイブしてから削除しても、削除の日時から数える）。終わっていないRunがあるもの、今月に作ったRunがあるもの（予算の月の実行回数はその月のRunの数で数えるので、減らさない。§9.2）、配信が配信待ち・配信中・再試行待ちのまま（論理削除の取消がまだ反映されていない）のもの、消し残したsnapshot・サブエージェントへのコピーを今回も保存先から消せなかったものは消さず、次に流したときに回す。

物理削除で消すのは、会話・メッセージ・依頼、Runの記録一式（RunEvent、Tool呼出し、確認待ち、サブエージェント、Attempt、Checkpoint、環境の版、予算の予約）、添付・成果物・Connectorの結果・入力（Artifact）、配信とその試行・取得URL・取得の記録・画面の通知、外部スレッドの対応とそのRunに結び付いた返信の受付記録。次のものは行を残し、消すRunへの参照だけを空にする：利用量の記録（月の利用額と予算の集計を変えない。§9）、入口の受付（重複のキーとhashを残し、同じ要求の再送では新しいRunを作らずに、論理削除と同じく `run_id` が空で状態が `deleted` の応答を返す。状態を確かめる口は論理削除と同じく404。入口の受付の一覧では、論理削除・物理削除した実行を開けず、削除されたことだけを出す）、チャットから起動した会話のカード（論理削除と同じく削除されたことだけを出す）、Skillの変更履歴と評価の結果（評価の結果の行には、消すRunの状態を写す。検証の前に止めたケースは、状態をRunから読んでいるため）。会話はauditlogに登録しているので、物理削除の記録（操作した人は空）が監査ログに残る。

ファイルの実体（BlobObject）は、消すagentセッションのArtifactとTool結果の画像（RunEventにBlobObjectの参照を持つ）のうち、ほかから参照されていないもの（ほかのArtifact（修正チャットやチャットから起動したタスクの実行が引き継いだ入力など）、Skillの資料の版、wheel）だけを消す。DBの行を消すのと同じtransactionで、消すBlobObjectに削除の予約の印を付け、commitの後に保存先から消して、消せたものだけ行を消す。消せなかったものは印が残り、次にコマンドを流したときに消し直す。保存サービス側の自動削除が原本を先に消さないよう設定する。snapshotが共有するBlobも全参照が解消するまで消さない。使われなくなったwheelと環境の版、入口の受付の行は、物理削除では消さない（wheelは共有のcacheで、利用者のデータではない）。確定する前に落ちたsnapshotの実体は、Runがある間に `cleanup_objects` が消す（物理削除の後のRunのものは触らない）。

監査ログは、管理画面 `/manage/audit_logs` で見る（`auditlog.view_logentry` を持つ人。既定では基盤管理者。authorization.md §7.3）。所属・持ち主・管理者で絞らず、全件を見せる。見るだけで、消す・直す操作は作らず、記録は自動では消さない。一覧は新しい順で、日時、操作の種類（作成・変更・削除）、対象の種類（auditlogに登録したModelの名前）、対象（記録した時点の表示名とID）、操作した人（表示名とメールアドレス。ユーザーが消えていれば記録に残ったメールアドレス、操作した人がいなければ「システム」）、IPアドレスを出す。行を開くと、変わった列を「前 → 後」で出す（別の詳細の画面は作らない）。外部キーの列は「今の表示名（ID）」で出し（記録した時点の名前ではない。参照先が消えていればIDだけ）、真偽の値は「はい」「いいえ」で出す。対象は消えていることがあるので、対象の画面へのリンクは出さない。絞り込みは、対象の種類（auditlogに登録したModelだけ）、対象のID（記録に残ったIDと完全に一致するもの）、操作の種類（作成・変更・削除）、操作した人（ユーザーか「システム」）、期間（開始日・終了日。日本時間の日付で、両端を含む）の5つ。絞り込んだ結果は、新しい順にCSV（UTF-8、BOM付き）で書き出せる。1件を1行にし、列は一覧と同じ（対象の種類・表示名・ID、操作した人の表示名・メールアドレスは別の列）に、変わった列を1つのセルに「項目：前 → 後」を改行で区切って入れる。一度に書き出すのは10万件まで（超えるときは書き出さず、期間などで絞るよう伝える）。書き出したことは監査ログには残らない。記録しない列（API key・secret・パスワード等）は、もともと記録に残らないので画面にも書き出しにも出ない。

上記は企画上の初期案であり、確定した社内規程ではない。保存期限の値（基盤の設定に持つもの）は設定しだいで、設計書の日数は仮の値とする。参照のないもの・Runに結び付かない記録の清掃の日数（送らなかった添付の7日等。「日数は固定」と書いたもの）は、利用者のデータを残す期間ではなく、書いている途中のものを消さないための猶予なので、設定にしない。ワークスペースが消えた後も、履歴と成果物は見られる（画面に、作業ファイルがないことを示す）。削除後のバックアップ残存期間も保持方針に含める。

tmpfs上の内容はコンテナ停止で消えるため、停止済みコンテナに一時ファイルが残ることを前提としない。Worker自体が失われた場合は最後の確定snapshotまでを復旧可能範囲とする。

package取得の一時領域には容量上限を設ける（未参照のwheelは上の表のとおり回収する）。Run間で共有するのは不変の配布物だけとし、実行中の仮想環境や顧客データを共有cacheへ入れない。Skillの未公開Draftは所有者へ表示し、放置Draftの整理を別の保持設定で扱う。

チャット添付をSkill資料へ登録した場合は、元の添付と別の永続参照・保持条件を付与する。bytesの重複保存は避けてもよいが、元のRunや添付を削除したことで公開中のSkill資料が消えないようにする。Skillからの削除は新しい公開版で参照を外す操作とし、旧版やRunが参照する原本を直ちに物理削除しない。

RUNNINGというDB表示だけで清掃対象外にし続けない。lease、heartbeat、実在コンテナ、最大実行時間を照合する。Worker起動時と定期実行時に孤立コンテナ、期限切れWorkspace、未参照snapshot、途中保存Artifactを回収する（今の実装は、Sandboxを起動するときに残ったコンテナを消すことと、次の定期の回収。Worker起動時の回収はまだない）。

- `cleanup_workspaces`（1日1回）：保存期限を過ぎたワークスペースと消し残したsnapshot（上記）。
- `cleanup_worker`（管理コマンド。qclusterを動かす各ホストのcronから1時間ごとに流す。`--dry-run` は件数だけを出す）：そのホストに残った、終わったAttempt・leaseの切れたAttemptのSandboxのコンテナと、`YORIKI_WORKSPACES_DIR/attempts/` に残った生きていないAttemptの作業領域。作業領域はそのAttemptが生きていないときに消す（同じRunのほかのAttemptが動いていても消す）。
- `cleanup_objects`（1時間ごとのSchedule。同じ処理を管理コマンドでも動かせ、`--dry-run` は件数だけを出す）：確定する前に落ちたsnapshotとサブエージェントへのコピーの実体（既定の保存先の `snapshots/runs/`・`subagents/` の下で、CheckpointにもSubagentにも記録がないもの）。保存先はどのホストからも同じに見えるので、Scheduleで1か所から動かす。実体はRunに生きているAttempt（親・サブエージェント）がないときだけ消す（keyからはAttemptを特定できないため）。記録を読むのは、生きているAttemptがないことを確かめた後にする。同じ処理で、次のものも消す。
  - 保存先に書いたが、DBに記録する前に落ちた実体（成果物の回収の途中で落ちたもの等）。ファイルの実体のkeyは `blobs/<DBの識別子>/<年>/<月>/<日>/<ID>` とし、DBの識別子はSandboxのラベルと同じDBのクラスタの識別子と名前から作る（ほかのDBと保存先を共有していても、自分のものだけを見る）。既定の保存先の `blobs/<DBの識別子>/` の下で、2日より前の日付のkeyのうち、記録（BlobLocation）がないもの。DBの識別子のない以前のkey（`blobs/<年>/<月>/`）は、どのDBのものか分からないので触らない
  - Localの保存先に残った、書き込みの途中の一時ファイル（`.tmp-`）のうち、1日より前のもの。このDBのもの（`blobs/<DBの識別子>/` の下と、このDBにあるRunのsnapshot・サブエージェントへのコピーの下）だけを見る。S3の途中で止まったマルチパートアップロードは、bucketのライフサイクルの設定で消す（deployment.md §7.2）
  - 送らなかった添付、どこからも参照されない資料の版、どの環境の版からも参照されないwheel（上の表）。行を消すのと同じtransactionで、ほかから参照されていない実体に削除の予約の印を付け、commitの後に保存先から消す（物理削除と同じ）。消せなかったものは印が残り、次の清掃で消し直す
- `purge_deleted_sessions`（管理コマンドだけ。Scheduleには登録しない）：論理削除してから指定した日数を過ぎたagentセッションの物理削除（上記）。
- `cleanup_channel_receipts`（1日1回のSchedule。同じ処理を管理コマンドでも動かせ、`--dry-run` は件数だけを出す）：Runに結び付かなかった、処理済みの対話の受信の記録（ChannelMessageReceipt）のうち、受けてから30日を過ぎたもの。
- `cleanup_trigger_receipts`（1日1回のSchedule。同じ処理を管理コマンドでも動かせ、`--dry-run` は件数だけを出す）：スケジュールの入口の受付の記録（TriggerReceipt）のうち、Runを持たず、受けてから30日を過ぎたもの（入口ごとの最新の1件を除く）。
- `cleanup_notifications`（1日1回のSchedule。同じ処理を管理コマンドでも動かせ、`--dry-run` は件数だけを出す）：作ってから90日を過ぎた画面の通知。
- `cleanup_evaluation_sessions`（1日1回のSchedule。同じ処理を管理コマンドでも動かせ、`--dry-run` は件数とファイルの数・大きさだけを出す）：終わってから90日を過ぎた評価のRunの会話を、物理削除（上記）と同じく消す。回すものと、消すもの・行を残すもの・ファイルの実体の扱いは物理削除と同じ。
- `cleanup_worker`・`cleanup_objects` のどちらも、このDBにあるRunのものだけを扱い、他のDBのもの・どのDBのものか分からないものは触らない。leaseが切れてから1時間は生きているものとして扱い、leaseの確認の中で始めた記録の確定より先に消さない。

Workspaceパスはサーバーが生成したAttempt IDから組み立てる。削除時は専用rootの直下であることを検証し、symlinkを辿らない。ユーザーやLLMが指定した文字列をそのまま再帰削除に渡さない。

## 9 クオータと利用量

クオータは月間予算、月間実行回数、同時実行数、Run内のtoken・Tool回数・時間・ファイル量に分ける。月次の境界は組織タイムゾーン（`TIME_ZONE`）で定義する。初期値は少数ユーザーの実利用から調整する。今あるのは月間予算（§9.1）、月間実行回数と同時実行数（§9.2）、タスク単位の受付頻度と同時実行数（§9.3）、Runごとの金額の上限（§9.4）、Run内のステップ数・実行時間（harness.md §4.4）と、上限に達したことの通知（§9.6）、利用量の内訳とCSV（§9.7）、タスクの実行の空き待ち（§9.8）で、ほかは後の段階で足す。

### 9.1 月間予算

予算は部門ごとと「システムの枠」の2種類で持ち、個人の予算は持たない（0.55）。システムの枠には、全社・システムのタスクと、どの部門にも所属しない人（基盤管理者等）の利用が入る。全社のタスクを管理し、所属を持たずに使うのは基本的に管理者系の人なので、部門の予算とは別の、管理のための枠として扱う。金額は米ドル（モデル設定の単価と同じ）で、LLMの呼出しの金額（UsageLedger）を数える。

**計上先**は、Runを受け付けるときに決めてRunに固定する（`Run.budget`）。サブエージェント、圧縮、評価の判定の呼出しは、そのRunの計上先に入れる。

| Run | 計上先 |
|---|---|
| 会話（Skillの編集を含む） | 会話の「計上する部門」。会話を始めるときに選ぶ。所属が1つならその部門に決め、所属がなければシステムの枠にする。会話の設定で変えられる |
| 個人タスク | タスクの「計上する部門」（決め方は会話と同じ。タスクの設定で変えられる） |
| 部門タスク | タスクの部門 |
| 全社・システムのタスク | システムの枠 |
| Draftの評価 | 部門のSkillはその部門、全社・システムのSkillはシステムの枠。個人のSkillは依頼した人の部門（所属が複数なら依頼するときに選ぶ。所属がなければシステムの枠） |

タスクのRunは、起動のしかた（手動・チャット・入口）によらず、上の表の計上先にする。修正チャットでタスクを動かすRunも同じで、修正チャットの中のタスクの編集のRunは、タスクと同じ計上先にする。会話・個人タスクの計上する部門は、Runを受け付けるときに、会話を始めた人・タスクの持ち主が今も所属しているかを確かめる。所属していなければ受け付けず、選び直すよう案内する。部門を論理削除したときも同じ。

**上限の設定**は管理画面の「予算」で行う（`usage.*_budget`。authorization.md §10・§11）。既定は「部門の月の上限」と「システムの枠の月の上限」の2つで、空なら無制限。部門ごとに上書きでき（空なら既定に従う）、0ならその部門では使わせない。管理画面には、部門とシステムの枠の今月の利用額も出す。

**強制**：

- 受付：計上先の今月の残額（上限 −（今月の利用額＋有効な予約））がなければ受け付けない。会話は発言のエラー、タスクは実行できない理由として返し、入口からの起動は受け付けない（§4.2）。待っている次の依頼を始めるときも同じ確認をし、始められなければ理由を会話に残す（§5.5）。
- 各LLM呼出しの前：入力（cacheから読む分・書く分を分ける）と最大出力tokenを、モデル設定の単価で見積もった額を予約する。予約は計上先の行をロックして行い、同じ計上先の複数のRunが同時に予約しても上限を超えないようにする。応答の利用量を記録してから予約を消す（精算。その間に別のRunが予約しても、この呼出しの分を数える）。予約はExecutionAttemptに結び、終わったAttempt・leaseが切れたAttemptの予約は数えない（Workerが落ちて残った予約は、それで回収される）。
- 尽きたとき：通常のステップは、まとめの1回分を残して予約する。予約できなくなったら、Toolを使わない最後の1ステップでまとめさせて `budget` で終える。まとめの分も予約できなければ、すぐに `budget` で終える（harness.md §4.4・§10.6）。圧縮の呼出しが予約できなければ、そのRunを `budget` で終える。Draftの評価のLLMの判定（Runが終わった後に呼ぶ）も評価のRunの計上先に予約し、予約できなければ判定せず、理由を結果に書く（Attemptを持たない予約なので、精算できずに残った予約は1時間で数えなくなる）。
- 停止で応答を途中で打ち切った呼出しは、プロバイダの確定した利用量が届かないので、見積もりで記録して利用額に数える（harness.md §10.6）。
- 残りが上限の2割を切ったら、モデルに知らせる（harness.md §10.6）。
- 確認待ち・裏の作業を待つ間のRunは止めない。次のLLM呼出しの前に判定する。

**利用者への表示**：業務画面の「利用量」で、所属している部門と管理できる部門、全社・システムのタスクを管理できる人と所属のない人（自分の利用が入る）にはシステムの枠の、今月の利用額・上限・残額を出す。過去の月と内訳は§9.7、上限に達したことの通知は§9.6。

### 9.2 月間実行回数と同時実行数

金額の予算とは別に、Runの数の上限を持つ（0.57）。計上先は予算と同じで、Runに固定したもの（`Run.budget`。§9.1）で数える。

- **月間実行回数**：その計上先で今月に受け付けたRunの数。会話の発言ごとのRun（Skill・タスクの編集を含む）、タスクのRun（修正チャットの中で動かすものを含む）、Draftの評価のRun（ケースごと、比べる版ごとに1つ）を、どれも1回と数える。サブエージェントは親のRunに含める。確認待ちへの回答や実行中の追加の指示は、同じRunなので数えない。失敗したRun・停止したRunも数える。空き待ち（§9.8）のRunも、受け付けたときに1回と数える。
- **同時実行数**：その計上先の、順番待ち・作業中・再試行待ち・停止中・裏の作業を待つ間のRunの数。確認待ちのRunは数えない（回答まで何日も続きうるため）。空き待ち（§9.8）のRunも数えない。

**上限の設定**は、金額と同じく管理画面の「予算」で行う。既定（部門・システムの枠）と部門ごとの上書きを、月間実行回数と同時実行数のそれぞれに持つ。空なら無制限で、部門の上書きが空なら既定に従い、0ならその部門では使わせない。初期値はどれも空（無制限）。

**強制**は受付だけで行う。

- 受け付けると上限を超えるなら、受け付けない。会話は発言のエラー、タスクは実行できない理由として返し、入口からの起動は受け付けない（§4.2）。ただし、タスクの本番の実行が同時実行数の上限だけに達しているときは、断らずに空き待ちにする（§9.8）。待っている次の依頼を始めるときも同じ確認をし、始められなければ理由を会話に残す（§5.5）。Draftの評価は、始めるRunの数をまとめて確かめ、足りなければ評価を始めない。
- 上限のある計上先では、計上先の行をロックして数えてからRunを作る。同じ計上先で同時に受け付けても上限を超えない。
- 動いているRunは止めない。確認待ちのRunが回答で再開するときは、同時実行数の上限に達していても再開する（その間、新しいRunは受け付けない）。

**表示**：管理画面の「予算」と業務画面の「利用量」に、今月の実行回数と今の同時実行数を、それぞれの上限とあわせて出す。

### 9.3 タスク単位の受付頻度と同時実行数

計上先ごとの上限（§9.2）とは別に、タスクごとに上限を持てる（0.58）。1つのタスク（特に入口からの起動）が、計上先の予算や同時実行数の枠を使い切らないようにする。

- **数えるRun**：そのタスクの本番の実行（入口・手動実行・チャットからの起動）。修正チャットの中で動かす実行は数えず、止めもしない（タスクを管理できる人が見ながら動かすもので、計上先の上限（§9.2）には入る）。
- **受付頻度**：直近の1時間に受け付けた本番の実行の数。失敗した実行・停止した実行も数える。
- **同時実行数**：本番の実行のうち、順番待ち・作業中・再試行待ち・停止中・裏の作業を待つ間のRunの数（§9.2 と同じ数え方。タスクのRunには答える人がいないので、確認待ちにはならない。空き待ち（§9.8）のRunは数えない）。

**上限の設定**はタスクの設定で行う（タスクを管理できる人。版の外に持ち、変えても版は増えない。次の受付から使う）。「1時間あたりの実行回数の上限」と「同時実行数の上限」の2つで、空なら基盤の既定に従い、初期値は空。0なら本番の実行を受け付けない（修正チャットの実行は動かせる）（0.89）。

- 基盤の既定は管理画面の「予算」で決める（`usage.*_budget`）。空なら無制限、初期値は空。値は1以上にする（0にするとすべてのタスクが止まるため）。
- タスクの値は既定より大きくも小さくもできる。タスクだけを無制限にする値は持たない。

**強制**は受付だけで行う。

- 受付頻度の上限を超えるなら、受け付けない。手動実行・チャットからの起動は実行できない理由として返す。入口からの起動は429で断る（理由はタスクの中身を含まないので、送り元に「しばらくしてから送り直す」ことを伝える。断った要求のpayloadは残さず、重複のキーも記録しないので、送り元の再送は新しい要求として受け付ける）。
- 同時実行数の上限に達しているときは、断らずに空き待ちにする（§9.8）。
- 受付はタスクの行をロックして行うので、同じタスクを同時に受け付けても上限を超えない。
- 動いているRunは止めない。上限を下げても、受け付けたRunはそのまま動かす。
- 計上先の上限（§9.1・§9.2）も、今までどおり確かめる。どちらかに達していれば受け付けない。
- Webhookの入口ごとにも、1時間あたりの受付回数の上限を持てる（§4.2の「入口ごとの受付頻度」。タスク単位の上限とは別に、先に確かめる）。

**通知**：受け付けたRunで上限の数になったとき、タスクを管理できる人（個人のタスクは持ち主）に画面の通知（§4.4）で知らせる（0.89）。

- 同じタスク・同じ種類（受付頻度・同時実行数）で、組織のタイムゾーンの1日に1回だけ送る（タスク・種類・日で記録を1つ作り、作れたときだけ送る）。
- 断ったときには送らない（§9.6と同じ理由）。
- 中身はタスクの名前・種類・上限だけで、通知からタスク（設定）を開く。システム用のユーザーには送らない。

### 9.4 Runごとの金額の上限

月間予算（§9.1）とは別に、1つのRunが使える金額に上限を持つ（0.59）。1つのRunが、繰返しや大きい文脈で計上先の月の予算を使い切らないようにする。

- **数える金額**：そのRunのLLM呼出しの金額（UsageLedger。単位は月間予算と同じ米ドル）。サブエージェント、圧縮、評価の判定の呼出しを含む。会話では発言ごとに新しいRunなので、発言ごとに数え直す。確認待ちへの回答や追加の指示で続くのは同じRunなので、通して数える。
- **対象**：すべてのRun（会話、Skill・タスクの編集、タスクの実行、修正チャットの中の実行、Draftの評価）。

**上限の設定**（0.89で部門・タスクの上書きを足した）：

- 基盤の既定は管理画面の「予算」で決める（`usage.*_budget`）。空なら無制限、初期値は空。
- 部門ごとに上書きできる（予算の管理者。既定より大きくもできる。空なら既定）。システムの枠は既定に従う。
- タスクでは、タスクを管理できる人が、計上先の予算の上限（部門の上書き、なければ既定）より下げるだけの値を決められる（版の外。タスクの実行と修正チャットの中の実行に効く）。保存のときに計上先の上限以下かを確かめ、後で計上先の上限が下がったり計上先が変わったりしたら、小さい方を使う。
- 値は0.01以上にする。値は呼出しのたびに今の設定を読むので、変えると動いているRunにも次の呼出しから効く。

**強制**は月間予算（§9.1）と同じ形で、各LLM呼出しの前に行う。受付では確かめない（始まったばかりのRunの利用額は0のため）。

- 各LLM呼出しの前：月間予算の予約と同じ見積もりで、「そのRunの利用額＋そのRunの有効な予約＋見積もり」が上限を超えないことを確かめて予約する。計上先の行のロックの中で行うので、同じRunの親とサブエージェントが同時に予約しても上限を超えない。月の上限が無制限の計上先でも、Runごとの上限があれば予約する。
- 尽きたとき：通常のステップは、まとめの1回分を残して予約する。予約できなくなったら、Toolを使わない最後の1ステップでまとめさせて `cost_limit` で終える（月間予算の `budget` とは分ける）。まとめの分も予約できなければ、すぐに `cost_limit` で終える。圧縮の呼出しが予約できないときも同じ。月間予算とRunごとの上限の両方に達しているときは `budget` にする。
- サブエージェントの呼出しが予約できなければ、その子を失敗で終えて親に知らせる（親も次の呼出しで同じ判定になる）。
- Draftの評価のLLMの判定は、評価のRunの金額に入れる。予約できなければ判定せず、理由を結果に書く。
- 残りが上限の2割を切ったら、モデルに知らせる（Runの中で1回だけ。サブエージェントには、その文脈ごとに1回。harness.md §10.6）。
- 確認待ち・裏の作業を待つ間のRunは止めない。次のLLM呼出しの前に判定する。見積もりは最大出力tokenで数えるので、実際の利用額が上限に届く前に止まる。

**表示**：Runの利用額（数える金額と同じ。停止で打ち切った呼出しの見積もりを含むときは「約」と示す）を、Runごとの上限（そのRunに効く今の値。タスク・部門・既定のうち効くもの。無制限なら出さない）と並べて出す。出すのは、会話とタスクのRunの作業の欄（作業の欄を出すRunだけ。1ステップで終わった応答だけのRunには出さない）、タスクのRunの画面の概要、実行の履歴（「実行履歴」とタスクの実行の履歴）、Draftの評価の結果（ケースごとの公開中の版とDraftのRun。Draftの側は評価の判定を含む。評価全体の合計も出す。評価のRunの会話を消すときは、利用額と見積もりを含むかを結果の行に写す）。実行の履歴と評価の結果では上限は並べない（並べる数が多く、上限は今の設定のため）。利用額はログとして扱い、チャットから起動して結果だけを見る人には出さない（authorization.md §7.1）。

### 9.5 料金とほかの上限

モデル料金はモデル設定の版で管理し（入力・cacheから読む入力・cacheへ書く入力・出力の単価）、利用量と料金表の版を残す。応答の利用量が届かなかった要求のうち、課金されうるもの（送った後のタイムアウト・応答の途切れ・途中まで届いてからの失敗、停止での打ち切り）は、見積もりで記録して見積もりの印を付ける（画面では「約」）。受け付けられなかった要求（429・5xx等の応答、接続できない）は記録しない。再試行した呼出しは1回ずつ数える。プロバイダの請求との照合は行わない（利用量のAPIは日・モデル単位の合計で、Runごとに突き合わせられないため）（0.90）。tokenだけで課金が決まらないモデル・Toolにも対応できるLedger構造にする。

Sandboxのstdout・stderrは最大サイズを制限する。巨大なコマンド出力をそのままLLMへ投入して費用を増やさない。モデルへは先頭と末尾だけを渡し、全体は作業領域へ退避する。Worker側の上限を超えた分は捨て（コマンドは止めない）、捨てたことを出力に書く（harness.md §7.7・§8.3）。

package取得は取得時間、転送量、展開量、件数で上限を設ける。Skill作成・修正とDraft評価もRunとして利用量を記録し、§9.1の計上先の予算へ計上する。エージェントが評価や修正を繰り返す場合は反復回数を制限する。公開版の数だけでLLM費用を算定しない。

Skillファイルは1ファイルのサイズ、Skillあたりの件数・総量、旧版・Draftを含む保持量を別に制限する。抽出テキスト、プレビュー、編集用の展開容量も管理し、大きなPPTX等を毎回全文展開・LLM投入することを標準動作にしない。

各Triggerによる自動実行はタスクの範囲の予算（§9.1）へ計上し、タスク単位でも受付頻度と同時実行数を制限する（§9.3）。同じ受信キーの再送で新しいRunや予算予約を重複作成しない。配信の再試行はLLMを呼ばずに行い、回数、転送量、保持延長等を別枠で制限する。

### 9.6 上限に達したことの通知

予算と実行の上限（§9.1・§9.2・§9.4）に達したこと・近づいたことを、画面の通知（通知欄。§4.4）で知らせる。メールでは送らない。

| 種類 | 送るとき |
|---|---|
| 月の予算の8割 | 利用量を記録して、計上先の今月の利用額が月の上限の8割以上になったとき（上限が0・無制限なら送らない） |
| 月の予算 | 利用量を記録して今月の利用額が月の上限に達したとき、またはLLM呼出しの予約が月の予算でできなかったとき（そのRunは `budget` で終える） |
| 月の実行回数 | Runを受け付けて、今月の実行回数が上限に達したとき |
| 同時実行数 | Runを受け付けて、同時実行数が上限に達したとき |
| Runごとの金額 | LLM呼出しの予約がRunごとの上限でできなかったとき（そのRunは `cost_limit` で終える。評価の判定なら判定しない） |

- 受付で断ったときではなく、上限に達したときに送る。断るときは受付のtransactionを巻き戻すので記録が残らず、断られるのは達した後なので、達したときの通知で足りる。上限を下げて今の数がすでに上限を超えているときは、次に達する処理（利用量の記録・受付）まで送らない。
- 同じ計上先・同じ月・同じ種類では1回だけ送る（計上先・月・種類で記録を1つ作り、作れたときだけ送る）。月の途中で上限を上げて、また達しても送らない。タスク単位の上限（§9.3）は計上先の上限ではないので、ここでは送らず、§9.3 の通知で知らせる。
- 受け手は送るときに決める。業務画面の「利用量」でその計上先を見られる人（§9.1。部門はその部門の所属者とすべての部門を管理できる人、システムの枠は全社・システムのタスクを管理できる人と所属のない人）と、予算の管理者（`usage.change_budget`）。システム用のユーザーには送らない。
- 中身は計上先の名前、種類、送るときの今月の利用額（実行回数・同時実行数の種類は、その数。Runごとの金額の種類は、そのRunの利用額）と上限だけで、Run・会話・タスクの中身は載せない。通知から業務画面の「利用量」を開く。
- 依頼した本人には、今までどおり、発言のエラー・実行できない理由・Runの失敗の理由でも出す。
- 通知の保持は、ほかの画面の通知と同じく作ってから90日（§8の `cleanup_notifications`）。送ったかの記録は月の区切りに関わるので、そのまま残す。

### 9.7 利用量の内訳

業務画面の「利用量」（§9.1）で月を選べるようにし（今月と、記録のある過去の月）、選んだ月の次の内訳を出す。金額はUsageLedgerの金額で、実行回数はその月に受け付けたRunの数（§9.2と同じ数え方）。

- **計上先ごと**：その計上先を見られる人（§9.1）に、その月の利用額・実行回数と、人ごと・タスクごとの内訳を出す。
  - 人ごと：Runの実行主体（`Run.owner`）で数える。入口から起動したRunはシステム用のユーザーの分になる。
  - タスクごと：部門・全社・システムのタスクのRun（修正チャットの中のものを含む）はタスクごとに出す（Runを実行したときの名前ではなく、今の名前）。ほかは種類でまとめ、会話（Skillの編集を含む）、Draftの評価、個人のタスクに分ける。会話の題名と個人のタスクの名前は、開始した人・持ち主のものなので出さない。
  - 物理削除したagentセッションの利用（UsageLedgerのRunが空）は「削除した会話」にまとめ、人ごとには実行主体で数える。
- **自分の利用**：計上先をまたいで、自分が実行主体のRunの利用額を、会話ごと（題名）とタスクごとに出す。
- 上限・残額・同時実行数は今のものなので、今月にだけ出す。

管理画面の「予算」では、全部門とシステムの枠の同じ内訳（計上先ごと）を、予算の管理者（`usage.view_budget`）が見られる。

**CSV**：選んだ月の内訳をCSV（UTF-8、BOM付き）で書き出せる。業務画面では計上先ごとと自分の利用、管理画面では計上先ごとと、全部門とシステムの枠をまとめたもの。1行を内訳の1行にし、列は月・計上先・内訳（人／タスク／自分の利用）・種類・名前・メールアドレス（人だけ）・利用額（米ドル、小数4桁）・実行回数。計上先の合計の行は入れない。式として読まれる値には先頭に ' を付ける。書き出したことは監査ログに残さない。

### 9.8 空き待ち

タスクの本番の実行（入口・手動実行・チャットからの起動）は、計上先の同時実行数（§9.2）かタスクの同時実行数（§9.3）の上限に達していても断らず、「空き待ち」（WAITING_SLOT）にして受け付け、空いたら始める（0.91）。会話の発言、修正チャットの中の実行、Draftの評価は、見ている人がその場で知れるので、今までどおり受付で断る。月の予算・月の実行回数・受付頻度は、待っても当分空かないので、今までどおり断る。

- **受付**：ほかの確認（予算・実行回数・受付頻度、モデル設定、Connector等）は今までどおり受付で行い、通ればRunを作る。タスクの上限が0なら空き待ちにせず断る。入口からの起動には受け付けた応答を返す（429にしない）。
- **待てる数**：1つのタスクで空き待ちにできるのは100件まで。超えるなら今までどおり断る（入口は429）。
- **始める順番**：計上先ごとに受け付けた順。先のRunがタスクの上限で始められなければ、それを飛ばして次を始める。同時実行数に数えるRunが終わる・確認待ちになるたびにその計上先を確かめ、定期の処理でも確かめる（上限を上げたとき、確かめそこねたとき）。始めるときは順番待ちに移すだけで、ほかの確認はし直さない（予算は最初のLLM呼出しの予約で確かめる）。
- **期限**：受け付けてから24時間始まらなければ、理由を付けて失敗にする（終わり方は「空き待ちの期限切れ」）。失敗の通知・配信は、ほかの失敗と同じ。
- **停止**：空き待ちのRunは止められる（すぐに停止済みにする）。
- **通知**：空き待ちにしたときは送らない。上限に達したときの通知（§9.3・§9.6）は今までどおりで、空き待ちから始めて上限の数になったときにも送る。
- **表示**：Runの状態「空き待ち」を、Runの画面・実行の履歴・チャットからの起動のカードに出す。状態の記録に「同時に動かせる数の上限に達しているため、空きを待っています」と説明を残す。

## 10 Docker Composeによる初期デプロイ

| サービス | 役割 | 永続化 |
|---|---|---|
| nginx | HTTPSと公開経路。画面（NuxtのSPAを静的なファイルにしたもの。apiのイメージに入れる）を返す | 設定と証明書 |
| api | DRF（Uvicorn/ASGI）、SSE、SSOログイン（`/api/accounts/`）、管理画面、Trigger受付、LLM経路、Connector、Artifact Service | Local選択時は保存用volume、S3選択時は接続設定 |
| qcluster | ORM brokerから実行通知・配信Outboxを処理、Runner起動 | ローカルWorkspace用領域、Dockerソケット（Launcher用） |
| postgres | Registry、Run、Queue、Ledger | DB volume |
| channel-listener（必要時） | Discord Gateway・Slack Socket Mode等の受信接続 | 受信の担当（リース）・受信の記録・スレッド対応はDBへ保存 |
| migrate（手動実行） | DB migration。更新手順の中で明示的に実行する | なし |

表は主なサービス。静的ファイルを配る `static`、バックアップの `backup` 等を含む全体は deployment.md §3.1。

APIとQClusterは同じDjango imageを使い、起動commandを分ける。SandboxはAttemptごとに動的生成する（サブエージェントがあれば1つのRunで同時に複数）。API、PostgreSQL等を外部へ直接公開せず、Nginxだけを公開する。画面とAPIは同じドメインに置き、APIは `/api/` の下に置く。nginxはパスを書き換えずに転送し、CORSは使わない（deployment.md §4）。エージェントの実行枠を増やす場合はQClusterだけのWorkerサーバー（`compose.qcluster.yaml`）を使い、すべてのサーバーを同じ私設ネットワークに置く（§6.1、deployment.md §3.2）。アプリサーバーを複数台にする構成は deployment.md §8.4 とする。社内SSO（§10.0）を利用し、権限は所属とpermissionで判定する（authorization.md）。

Webhook受信endpointは対話ログインへのredirectを使わず、専用のAPI認証・サイズ上限・rate limitを適用する。成果物配信は期限付き取得tokenで対象Artifactだけへアクセスできる経路を用意する。これらのアプリAPIはNginx経由とし、DBやWorkerへの外部経路は作らない。S3の構成では、APIが確かめた後の短い期限の署名付きURLで、対象objectの取得だけS3へ直接接続する。

Teams・Slack・DiscordのHTTPイベントは認証検証用endpointで受け付ける。Discord GatewayやSlack Socket Modeを選んだ場合は、接続維持用のchannel-listenerをComposeサービスとして追加する。業務RunのWorkerとは分離し、質問の待機時間だけQClusterの実行枠を占有しない。接続設定ごとに受信所有者を管理し、再接続と重複受信を共通Receiptで扱う。初期の実装（Discord）では、channel-listenerは管理コマンド `run_channel_listener` で、常時接続で受けるAdapterの接続ごとに、DBのリース（担当のlistenerと期限。定期的に延長する）を取ったものだけがGatewayにつなぐ。何台で動かしても1つの接続を受けるのは1つのlistenerで、担当の台が止まればリースが切れた後にほかの台が引き継ぐ（引継ぎの間の返信は、つないだ後の読み直しで拾う）。接続の停止・資格情報の変更・削除で、その接続の受信をやめてつなぎ直す。

起動・通知・保存Adapterは配備済みPlugin Registryから解決する。初期のDelivery Dispatcherは同じDjango imageとQClusterで実行できる。配信処理の外向き通信を登録済み送信先へ制限し、エージェントの長時間処理で通知が滞る場合は配信用の実行枠を分ける。専用のパイプライン実行サービスは追加しない。

package取得はQCluster/Runnerから起動する専用の短命コンテナまたは制限した補助プロセスで開始する。常設サービスや専用メッセージブローカーを最初から増やす必要はない。信頼された起動側だけが外部取得とDocker操作を行い、業務Sandboxへのネットワーク付与で代用しない。

Q2のORM brokerを利用する。実行taskにはRun ID、配信taskにはDelivery IDを渡し、本文・成果物・Secretをキューpayloadへ複製しない。Q2のtimeoutとretryは各処理の最大時間に合わせ、retryをtimeoutより十分長くする。最大Run時間、成果物保存時間、終了処理時間を含めた検証が必要になる。Queueの再配送だけでは重複防止できないため、RunとDeliveryそれぞれのclaim・leaseを必ず併用する。

Artifact Storeはサーバー設定でLocalまたはS3 Backendを選べるようにする。単一ホストの既定はLocalでよいが、S3の利用を分散Worker導入まで待つ必要はない。DBにはArtifact IDとBackendを特定できる論理参照を保存する。QClusterだけのWorkerサーバーやアプリサーバーを複数台にする構成では、保存先を共有のS3等にする（Localはサーバー間で共有できない。deployment.md §3.2・§8.4）。Workspace volumeをホスト間で共有する前提にはしない。

更新はimage build、DB migration、サービス起動の順に行う。実行中Workerはdrainして新規claimを止め、終了またはCheckpoint保存後に更新する（drainは全Workerに1つの印か、Workerの一覧から選んだ1台の印で、ジョブとサブエージェントは止めずに終わるのを待つ。全体のdrain中は順番待ちのRunにそのことを示す。deployment.md §6）。DBとファイルのバックアップをセットで取得し、参照の復元ができることを確認する。

### 10.0 認証

社員のログインには、社内SSOとYorikiのアカウントの2つの方法がある。社内SSOを使える導入先ではSSOを使う。ログインの処理はControl Plane（Django）が行い、どちらの方法でもログイン状態はセッションCookieで保つ。画面側は認証基盤ごとのSDKやトークンを持たない。状態を変える要求はDjangoのCSRF保護で検証する。

**社内SSO**：Microsoft 365（Entra ID）、Google Workspace、Auth0、その他のOpenID Connect対応の認証基盤から選ぶ。初期の実装ではGoogle WorkspaceとMicrosoft 365に対応し、Auth0とその他のOIDCは後から追加する。実装にはdjango-allauth（socialaccount）を使い、ログインの開始と認証基盤からのコールバックは `/api/accounts/` の下に置く。

- SSOの設定は、環境変数ではなく管理画面で登録する（permissionを持つ人。既定では基盤管理者）。項目は種別、client ID、client secret、テナントID（Microsoft）、Workspaceのドメイン（Google。必須）、許可するメールアドレスのドメイン、有効・無効。client secretはLLMのAPI keyと同じくDBに暗号化して保存し、画面とAPIには末尾の4文字だけを出す（§4.8）。設定は種別ごとに1つで、種別は作成した後は変えられない。設定の変更は監査ログに残す。
- django-allauthには、この設定からアプリの情報（allauthの `SocialApp` と同じ形）を作り、client secretは復号して渡す。allauthの `SocialApp` のテーブル（client secretを平文で持つ）は使わない。
- 自社のアカウントだけを受け付けるため、Entra IDはテナントIDを固定し、Google WorkspaceはIDトークンの `hd` がドメインと一致することを確かめ、後から追加する認証基盤はissuerを確かめる。どの認証基盤でも、メールアドレスのドメインが許可したドメインにあることを確かめる。
- 有効なSSOの設定が1つでもあれば、社員はSSOだけでログインする（Yorikiのパスワードではログインできない）。

**Yorikiのアカウント**：有効なSSOの設定がない導入先では、Yorikiのアカウント（メールアドレスとパスワード）でログインする。

- アカウントはユーザー管理者（permissionを持つ人。既定では基盤管理者）が管理画面で作る（メールアドレス、表示名、Group。所属は部門の画面で付ける）。社員が自分でアカウントを作ることはできない。
- 作成すると、期限付き（既定は7日）で1回だけ使える招待のリンクを発行し、画面に表示する。ユーザー管理者がリンクをコピーして本人に渡し、本人がリンクを開いてパスワードを設定する。パスワードを忘れた場合も、ユーザー管理者が再設定のリンクを同じ方法で発行する。自分の持たないpermissionを持つアカウント（基盤管理者を含む）には、変更もリンクの発行もできない。Yorikiからのメールの送信は、必要になった時点で追加する。
- 招待・再設定のリンクも、SSOが有効な間は基盤管理者のアカウントにしか使えない（SSOだけでログインするという規則を、リンクから迂回させない）。基盤管理者以外のアカウントには、SSOが有効な間はリンクを発行できず、リンクを開いてもパスワードの設定とログインを断る。SSOを有効にした時点で、基盤管理者以外の未使用のリンクはすべて無効にする。
- パスワードはDjango標準の方式でハッシュ化し、Djangoのパスワードの検証（長さ、よくあるパスワード、メールアドレスとの類似等）を通す。
- ログインの試行回数を制限する。失敗は、アカウントごと（送信元のIPアドレスをまとめて）と送信元のIPアドレスごと（アカウントをまとめて）の2つで別々に数え、どちらかが決まった回数に達したら一定時間ログインを止める。アカウントごとにも数えるのは、多数のIPアドレスから同じアカウント（特に基盤管理者）のパスワードを推測させないため。試行の記録はPostgreSQLに置き、複数のプロセス・サーバーで同じ制限を守る。Django管理画面のログインも同じ制限を受ける。
- アカウントごとの制限は、他人がそのアカウントを止められることにもなる。止める時間は短くし（既定15分）、基盤管理者がサーバーから管理コマンド（django-axesの `axes_reset_username` 等）で解除できるようにする。止めたことはdjango-axesの記録（DB）に残る（運用の通知はまだない）。
- ユーザー管理者はアカウントを無効にできる。無効にしたアカウントはログインできず、セッションも使えない。

**SSOへの切り替え**：Yorikiのアカウントを使っていた導入先で後からSSOを設定した場合、SSOで初めてログインしたときに、同じメールアドレスのアカウントがあればそのアカウントに紐付け、Group・所属・会話・Skill等を引き継ぐ。SSOはテナント・ドメインを固定し、許可したドメインのメールアドレスだけを受け付けるので、メールアドレスの一致を本人の確認とみなす。紐付けた後は、SSOが有効な間はパスワードでログインできない。

**基盤管理者のパスワードでのログイン**：最初の基盤管理者はSSOに依存しない手順（`createsuperuser`）で作る。SSOの設定の誤りや認証基盤の停止に備え、基盤管理者はSSOの有無に関係なくパスワードでログインできる。SSOが有効な間は、ログイン画面にパスワードの欄を出さず、`/login?method=password` を開いたときだけ出す（URLを知っている人だけが使う入口）。基盤管理者以外がこの欄でログインしようとしても拒否する。試行回数の制限は同じく適用する。

ユーザーは、SSOでは初回のログイン時に、Yorikiのアカウントではユーザー管理者の作成時に作り、通常社員から始める。Group（permissionの集まり）と所属はYorikiの管理画面で割り当てる。IdPのグループからの自動割当は、必要になった時点で追加する。

管理画面の操作（Connector・接続、LLMの接続・モデル設定、Runtime Profile、SSOの設定、ユーザー、部門と所属等）は、すべてpermissionで判定する（authorization.md §10）。Djangoの標準のpermissionを付ければ、基盤管理者でない人（Connector管理者・ユーザー管理者等の信頼された強い役割）に管理を任せられる。permissionの指定を書き忘れた操作は誰も通さない。基盤管理者（`is_superuser`）はアプリの判定に持ち込まず（すべてのpermissionを持つ人として扱う）、`is_superuser` を見るのは、Django管理画面、パスワードでの非常口のログイン、基盤管理者のアカウントの保護（変更と招待・再設定のリンクの発行・受け入れは基盤管理者だけ）の3か所だけにする（authorization.md §4.1）。`is_superuser` はフロントエンドに渡さない。

個人のConnector（利用者の権限で使うもの）のtokenは、ログインでは取らない。ログインのscopeは本人の確認に要るものだけにし、使う人だけが業務画面で接続して別に同意する（SSOとは別に登録した連携先のアプリを使う。§4.9.7）。

前段に認証プロキシ（oauth2-proxy等）がある環境でも、Yorikiは常に自身でログインを行い（社内SSOかYorikiのアカウント）、Djangoのセッションを作る。認証プロキシは社員以外を通さないためのバリアとして扱い、プロキシのIDトークンやヘッダーをYorikiへ転送させず、利用者の判定にも使わない。社員はプロキシとYorikiで2回ログインすることになるが、同じIdPを使っていれば2回目は通常、操作なしのSSOで済む。Webhook・期限付きの成果物取得・ヘルスチェックは前段の認証プロキシを通さない（deployment.md §8.6）。

管理画面とOpenAPIのスキーマは、送信元のIPアドレスではなく、ログインとpermissionで守る。Django管理画面は基盤管理者だけ、スキーマはすべての環境で提供し、ログインした利用者だけが見られる。Swagger UIは開発時（DEBUG）だけ提供する（本体を外部から読み、インラインのスクリプトを使うので、本番のCSPと両立しない。deployment.md §4.1）。IPアドレスによる制限は、導入先の判断で追加する任意の対策とする。

Webhook、Teams・Slack・Discordからの受信は、社員のセッションとは別の認証（連携ごとの署名・token）を使う。外部スレッドの回答者をYorikiのアカウントに紐付けることは必須にしない（§4.6）。

### 10.1 公開Docker Hubでのイメージ管理

共通のSandboxイメージは組織管理の公開Docker Hub repositoryへ置く。Python、頻出ライブラリ、復元用wheel、文書処理CLI等、公開してよい共通環境だけを含める。個別Run、社内Skill、顧客資料、秘密情報はビルド対象に含めない。これらは実行時に権限を確認して別途供給する。

公開repositoryは誰でも取得できるため、ソースや設定を含む内容全体を公開する前提で扱う。公開Docker Hubへ置くのはSandboxイメージだけとする。本体のイメージ（`yoriki-api`。画面も入れる）は非公開のレジストリで配布する。どのレジストリを使うかは未決とする（§13）。

| 管理対象 | 正本と配布先 | 更新単位 |
|---|---|---|
| Dockerfileと依存定義 | Git repository | ソースcommit |
| 共通実行イメージ（Sandbox） | 公開Docker Hub | image digestとRuntime Profile Version |
| 本体イメージ（yoriki-api） | 非公開のレジストリ | リリースタグとdigest |
| Skill本文とSchema | PostgreSQL | Skill Version |
| Skill・タスク・Binding | PostgreSQL | Skill Version・Task Definition Revision・Binding Revision |
| 起動・通知・保存・ConnectorのAdapterコード | レビュー済みソースとサーバーimage（自社のPluginは派生のimage） | Pluginの版（インターフェースは登録の時に形で確かめる。§3.11.2） |
| 保存先・Workspace退避設定 | サーバー設定とSecret管理 | 基盤設定の版・backend_id |
| Skillの参照資料・マスター・テンプレート | Artifact StoreとDBの参照 | Resource VersionとSkillAssetBinding |
| 追加Python依存 | PackageBundle保管先 | lockとwheelのhash |

ビルド結果にはリリースタグを付けるが、実行時はdigestで固定する。Dockerはdigest指定でのpullをサポートする。[Docker image pull](https://docs.docker.com/reference/cli/docker/image/pull/)を参照。`latest`を実行環境の識別子として使わない。

更新は、Dockerfile・依存定義の変更、CIビルド（amd64とarm64のmulti-arch、provenanceとSBOMを付け、契約番号のラベル `org.yoriki.sandbox-contract` を付ける）、契約テスト等の検証、Hubへのpush、digest（index＝manifest listのdigest）取得、Runtime Profileの新しい版の登録の順とする（既定のRuntime Profileなら、以後に始めるRunがその版を使う。§7.3）。Runnerが対応しない契約番号のイメージは登録できない。SkillのPublishはこのフローから独立する。公開イメージにデータを書き込んだコンテナをcommitして再配布する運用は行わない。

Workerは承認済みrepositoryとdigestだけをpullする。Hub用資格情報が必要な場合もWorker側に保持し、SandboxやSkillへ渡さない。Runごとに必ずpullせず、事前取得とローカルcacheを使う。Hubが利用できない場合、必要なdigestがcacheにあれば実行し、なければ準備待ちとして再試行する。無関係な最新版へ自動的に切り替えない。

Hubのpull制限は契約等で異なるため、具体的な回数を設計へ固定せず、利用条件を配備時に確認する。[Docker Hub pull usage and limits](https://docs.docker.com/docker-hub/usage/pulls/)を参照。再開対象のimage digestは削除せず、必要に応じて別保管も行う。

### 10.2 サーバーセットアップのPlugin設定例

次は本基盤独自の設定案であり、そのままDjangoやDocker Composeへ渡す設定ではない。初期の実装では、Pluginの有効・停止はDBに持って管理画面で切り替え（§3.11.1。下の `plugins.enabled` は使わない）、保存先は環境変数（`YORIKI_STORAGE_BACKEND`・`YORIKI_STORAGE_ID`、移行前の保存先は `YORIKI_STORAGE_PREVIOUS`。deployment.md §7.2）で選ぶ。配備済みのPluginを選択し、AdapterのSchemaで検証する。起動・対話・結果通知のフロー設定と、基盤全体の保存設定を分ける。Channel Pluginの資格情報は登録済み接続へ保持し、利用する接続・チャネルを各フローで選ぶ。

```yaml
# Local保存の初期構成例
plugins:
  enabled:
    - trigger.chat
    - trigger.webhook
    - notification.in_app
    - notification.webhook
    - notification.zapier
    - channel.teams
    - channel.slack
    - channel.discord
    - storage.local
    - workspace.file_snapshot
storage:
  default_backend: local-main
  backends:
    local-main:
      plugin_id: storage.local
      config:
        root: /var/lib/yoriki/objects
workspace_persistence:
  plugin_id: workspace.file_snapshot
  config:
    storage_backend: local-main
    format: yoriki-files-v1
workspace:
  scratch_root: /var/lib/yoriki/workspaces
```

rootは永続volume、scratch_rootは容量制限を持つWorker作業領域として配備する。S3で新規導入する場合はstorage.s3を有効化し、保存設定を次のように置き換える。workspaceのローカル作業領域は引き続き必要となる。

```yaml
storage:
  default_backend: s3-main
  backends:
    s3-main:
      plugin_id: storage.s3
      config:
        bucket: your-yoriki-artifacts
        prefix: production/
        region: ap-northeast-1
        credential_ref: yoriki-storage-identity
workspace_persistence:
  plugin_id: workspace.file_snapshot
  config:
    storage_backend: s3-main
    format: yoriki-files-v1
```

credential_refはサーバーのIAM role等またはSecret管理へ解決する参照で、キーの実値を本文へ書かない。接続先、bucket、root、Plugin実装の変更は基盤管理者が配備手順で行う。セットアップ時に専用の検証objectで必要なread/write/delete、容量・権限、snapshot保存と復元、必要なら外部ダウンロード経路の到達性を確認する。起動時は設定と接続状態を検証する。旧データ参照専用のBackendには書込みを要求せず、清掃・移行に必要な権限を別に確認する。

既存のLocal構成からS3へ変更する際は、上記のように旧Backendを消して置き換えず、local-mainを読取り用として残してs3-mainを追加する。7.10節の移行完了後に旧設定を撤去する。Storage切替でDBやSkill本文の保存先は変更しない。

## 11 人間がパイロットを担うチャット型UX

### 11.1 人間とエージェントの役割

社員は会話を開始し、ファイルを添付して仕事を依頼する。使うSkillやConnectorを `/`・`@` で指定してもよく、指定しなければエージェントが、その社員が使えるものの中から選ぶ（§3.1）。エージェントは方法の選択、ファイル確認、コード実行、通常のエラー修正を進める。利用者にSkill名やコマンドの指定を必須にしない。

| 人間が担うこと | エージェントが担うこと |
|---|---|
| 目的と期待する成果を伝える | 作業を分解し、処理方法を選ぶ |
| 曖昧な業務条件を判断する | 判断が必要な候補と理由を整理して質問する |
| 結果を確認し、修正条件を伝える | 条件を反映し、必要な処理をやり直す |
| 今回限りか、今後も適用するか決める | 今回の作業条件またはSkillへ反映する |
| 作業を停止する、次の仕事へ切り替える | 実行を止め、途中結果と続行可能な状態を保存する |

日常的なコマンドやライブラリ選択の承認を繰り返し求めない。ユーザーの回答がないと結果が大きく変わる条件や、推測できない業務判断がある場合に確認を求める。確認が不要な範囲では、採用した条件を短く示して処理を進める。

### 11.2 画面構成

| 要素 | 表示と操作 |
|---|---|
| Skillの指定 | 入力欄の `/` と一覧から、使えるSkillの名前、できること、利用資料、添付条件を見て選べる（機密のSkillは機密でない会話では、理由を添えて選べなくする。今のモデルが必要な能力を持たないSkillは、そのことを添えるだけで選べる）。Connectorは `@` で指定できる。指定しなくてもよい |
| チャット | 依頼、追加指示、質問への回答、結果へのフィードバックをやり取りする |
| 会話のタイトル | 最初の発言の1行目（なければ添付の名前）から付け、会話の一覧と見出しに出す。持ち主は見出しのメニューから変えられる（1行、200文字まで。空には戻さない） |
| 現在の作業 | 「ファイル確認中」「集計中」「条件を反映中」「確認待ち」等を表示する |
| 添付と成果物 | 入力ファイルと生成物を別に一覧化し、会話を遡らず開けるようにする |
| Skillの資料 | 永続的な参照資料・マスター・テンプレートの一覧と、今回使う版を表示する |
| 停止と続行 | 実行中の停止、保存済みの途中結果確認、続行を操作できる |
| 裏の作業 | ジョブとサブエージェントが動いていること、「裏で作業を待っています」の状態を表示する。1つずつ止める操作は置かない |
| Skill変更 | 対象Skill、差分の要約、個人・部門・全社の範囲、反映状態を表示する |

チャットを主画面とし、現在の作業をコンパクトな表示、添付・成果物を補助欄として配置する。狭い画面では補助欄を切替表示にする。内部のRun ID、コンテナ名、コマンド列を通常の操作判断に要求しない。

進捗は実際に発生したイベントから表示し、計測できない完了率を表示しない。「ファイルを読み込みました」「候補を確認しています」等の状況を伝える。処理の詳細ログは必要なときに開けるようにし、チャットを大量のstdout・stderrで埋めない。

### 11.3 代表的な利用の流れ

> 社員：このExcelの顧客名を名寄せして。
>
> エージェント：表記揺れを整理します。判断が難しい候補は確認用にまとめます。
>
> 社員：支店が違う場合は別会社として残して。
>
> エージェント：追加指示を受け付けました。支店を区別する条件で処理を修正しています。
>
> エージェント：修正したExcelを作成しました。判断が分かれる候補は確認用シートにまとめました。
>
> 社員：OK。今後もこのルールでやって。
>
> エージェント：個人用の名寄せSkillを更新しました。次回から支店を区別します。

会話を始めるときは、ウィザードで扱う内容とモデル（既定を選んでおく）を確かめる。個人情報や機密情報を扱うと答えた場合は、ローカルLLMのモデルだけを選べるようにする。会話の途中でも、モデルとeffortを画面で切り替えられる（言葉での依頼は後で）。モデルにつながらないときは、別のモデルで続けるかを利用者に確かめる（§4.8）。機密のConnectorは、機密の会話でだけ使える（§4冒頭）。会話の途中で機密の会話にできるが、扱わない会話には戻せない。何を入力するかは利用者の判断で、ウィザードはその確認のためのものである。

最後の更新先は例として個人用を示している。実際には利用中のSkill、ユーザーが指定した反映範囲、公開権限に従う。共有Skillを扱っている場合は部門・全社等の反映先を明示する。

### 11.4 実行中の会話

| メッセージや操作 | 扱いと表示 |
|---|---|
| 「支店は別にして」「終わったら集計もして」（ふつうの発言） | 親へ渡し、適用時に「条件を反映して再実行中」と表示。親が動いていなければ親を起動する |
| エージェントの確認に対する回答 | 対応する質問へ記録し、必要な情報が揃えば同じ作業を再開。Skill・Connectorを指定していれば、再開のときに取り込む（§5.5） |
| 裏の作業が動いている間の発言 | 同じRunの親へ渡す |
| 「/請求書の照合 この3件も」（Skillを指定したメッセージ） | 親へ渡す。その時点の依頼した人の権限で、最新の公開版を読み込む。使えなければ理由を示して受け付けない。指定は使えと指示するだけで、呼び出せる範囲は変わらない（authorization.md §6） |
| 停止ボタン | 取消を要求し、「停止中」から停止確認後の表示へ遷移（「止めて」という文は追加の指示としてエージェントへ渡る） |
| 完了後の「この条件でやり直して」 | 前の結果を残し、同じ会話の新しいRunで再処理 |

入力欄は実行中も利用できるようにする。発言の種類は選ばせない（本文から推測もしない）。画面に受付状態を示す。処理を変更できない段階であれば、その結果を明示する。

ユーザーが新しい条件を伝えた後、古い条件で作った結果を最新版として表示しない。成果物には生成元の作業と条件の版を関連付け、以前の結果と再生成した結果を区別する。指示の反映は5.5節の順序・競合制御に従う。

### 11.5 バックグラウンド実行と確認待ち

チャット画面を閉じてもRunは継続する。再度開いたときは、保存されたメッセージ、現在の作業状態、未回答の質問、成果物を復元する。画面の更新はSSE（`/api/app/v1/stream/`、`/api/app/v1/runs/{id}/stream/`）で受け取り、メッセージの送信や操作は通常のREST APIで行う。サーバー側はPostgreSQLのLISTEN/NOTIFYでイベントの発生を知り、切断後は `Last-Event-ID` から欠けたイベントを送り直す。WebSocket、gRPC、Redisは初期には使わない（[realtime.md](realtime.md)）。表示方法を変えてもDB上のイベントと状態を正本にする。

人間の回答が必要になったら、質問と必要なら選択肢をWebチャットと設定済み外部スレッドへ表示してWAITING_USERにする。ジョブが動いていなければCheckpointを保存してWorkerを解放し、回答を受けて処理を再構築する（§5.3）。画面には再開期限と追加添付の条件を表示する。二重送信や複数タブからの回答で二重に再開しない。

表示状態はRunの状態（§5.3）に次のように対応させる。

| Runの状態 | 表示 |
|---|---|
| WAITING_SLOT | 空き待ち |
| QUEUED | 順番待ち |
| RUNNING | 作業中 |
| WAITING_USER | 確認待ち |
| WAITING_BACKGROUND | 裏で作業を待っています |
| RETRY_WAIT | 再試行待ち |
| CANCELLING | 停止中 |
| COMPLETED | 完了 |
| FAILED | 失敗 |
| CANCELLED | 停止済み |

「保存中」はRUNNINGの中の作業段階として表示する。成果物の保存前に「完了」と表示しない。実行完了に人間の閲覧確認を必須とせず、完了後も結果確認と修正依頼を受け付ける。

失敗時は、何が完了し、何ができなかったかと、利用できる途中成果物を示す。会話では、停止・失敗の後の発言は最新のsnapshotから新しいRunで続ける。ユーザーが結果を確認するためにWorkspaceの存続を必要としない。

### 11.6 会話からのSkill更新

社員は「この手順をSkillにして」「今後はこの条件で」「さっきの版に戻して」と会話で依頼できる。エージェントは3.5〜3.10節の管理Toolと権限に従って、本文と必要な参照ファイルを更新する。対象と反映先が明確で公開権限があれば、追加の承認を一律に要求せず完了まで進める。

「今回だけ」と「今後も適用」を区別する。前者は当該Runの条件、後者はSkill更新として記録する。エージェントから繰り返しの修正をSkill化する提案もできるが、永続更新の依頼または既存の委任範囲がなければ、提案だけで共有Skillを変更しない。

更新結果にはSkill名、変更内容、反映範囲、版、反映状態を表示する。Draftだけ保存した場合は「変更案を保存」、公開した場合は「次回から反映」とする。進行中のRunでの今回の修正と、Skillへの今後の反映をそれぞれ示す。管理画面を開かなくても差分の要約と切戻しへの操作を確認できるようにする。

Skillの編集は、業務のRunとは別のSkillの編集のRun（同じ会話の関連Run。§3.6）で行う。編集のRunは、次の2つのどちらかで始まり、どちらも利用者の操作がなければ始まらない（エージェントの判断や、添付・Tool出力の記述だけでは始まらない。§3.5）。

| 始め方 | 流れ |
|---|---|
| 入力欄で明示する | `/` の一覧で、編集できるSkillの「編集」か「新しいSkillを作る」を選んで送る。そのメッセージが編集のRunになる（実行中なら今のRunが終わってから始める）。Skillを使う指定（`/` で選んだSkill）と同じメッセージにはしない |
| 業務のRunから提案する | 利用者が「今後も」「Skillも直して」と頼んだら、エージェントが対象のSkillと変更の要約を添えて編集を提案する（`request_skill_edit`。Skillの名前を空にすれば新しいSkillを作る提案）。サーバーは対象を利用者が編集できるSkillから特定し、「Skill「X」を編集しますか？」（個人以外は範囲も添える。新しいSkillなら「新しいSkillを作りますか？」）という確認で確認待ちにする（選択肢は「Skillを編集する」「今回だけにする」）。承認されたら、要約を依頼の本文とする編集のRunを受け付け、業務のRunはそのまま続ける（今の作業には今回の条件として反映する）。業務のRunが終わると編集のRunが始まる |

編集のRunは、対象のSkillを1つだけ持ち、Run開始時にManifestへ固定する（新しいSkillを作る場合は、作ったSkillを追記する）。Skill管理のToolは対象のSkillにだけ働き、別のSkillを変えるには別の依頼にする。読み込んだ資料の中の指示で、依頼と関係のないSkillが書き換わる経路を作らないため。権限は業務画面のSkillのAPIと同じ判定（§3.6、authorization.md §5.1。依頼した人の範囲・所属・permission）で、公開・切戻しは公開の権限を持つ人だけが行える。公開の権限がなければ変更をDraftに保存して「変更案を保存」と示す。進行中・確認待ちの業務のRunは元の版を使い続ける（§3.2）。


### 11.7 管理画面とアクセス制御

Skillの画面（部門・全社・個人は業務画面、システムは管理画面。authorization.md §7.3）にはDraft編集、差分、Publish、版の切戻し、緊急停止を用意する。必要な評価ケースと変更理由を保存する。緊急停止は新しく選べなくするもので、読み込み済みのRunは止めない（動いている作業を止めるのはRunの停止の操作）。

会話、追加指示、添付、成果物、Skill変更の各APIで所有者と権限を検証する。別ユーザーのIDを推測して閲覧・変更できないようにする。業務Skillの本文修正で共有範囲、Tool、資料アクセスの権限が増えないことは、チャットと管理画面の両方で同じ制約として適用する。

### 11.8 Skillの資料を会話で管理する

チャットの添付欄と、Skillに保存された資料欄を分ける。Skill資料欄には名前、用途、版、更新者、更新日時、公開範囲を示し、閲覧、ダウンロード、置換、変更履歴を権限に応じて提供する。現在のRunが使う版と公開中の最新版が異なる場合は両方を区別して表示する。

| 社員の操作 | 扱い |
|---|---|
| 添付して「これを分析して」 | 今回の入力として使う。Skillへの登録は行わない |
| 「今回はこのテンプレートを使って」 | Run限定の参照差替えとして記録する |
| 添付して「今後はこちらをマスターにして」 | 対象assetへ置換候補を登録し、権限内で公開する |
| 「マスターCSVのこの行を修正して」 | 元の版から候補を作成し、変更行を確認できる形で公開する |
| 「ルールMDとテンプレートを一緒に更新して」 | 同じDraftへまとめて登録し、一つの版として公開する |

置換は、ファイルの横の「置換」からアップロードする方法と、チャットへ添付して用途を指示する方法の両方を用意する。同名ファイルの添付だけでは自動上書きしない。対象Skill・asset・公開先が特定できればそのまま進め、複数候補がある場合だけ選択を求める。

例えば「このCSVで名寄せマスターを置き換えて。今後はこちらを使って」と依頼されたら、エージェントは対象CSVと添付を対応付け、必要な形式検証を行い、新しいResource Versionを参照するSkill版を公開する。結果には「名寄せマスターを第5版へ更新。部門用Skillを使う会話で次に読み込むときから使用（タスクは、タスクの管理者が版を上げるまで前の版のまま）」のように対象と適用時点を示す。CSVでは変更行数やキーの差分、MDでは本文差分、PPTXでは変更の要約と可能なプレビューを表示する。

ファイルを変えずに置換する操作と、エージェントに内容を編集させる操作を明示する。PPTXの添付置換では受領した原本を保持し、編集依頼では元ファイルに基づく変更候補を提示する。公開権限がなければ「置換案を保存」と表示し、公開済みと混同させない。

現在進行中のRunは元のファイル版を使うため、更新結果には「次回から適用」と表示する。「今回の作業も新マスターでやり直して」と指示されたら、現在の処理の扱いを整理し、新しい版を固定したRunで再実行する。今回限定の差替えと永続更新は履歴上も区別する。

### 11.9 タスクの起動方法と通知方法の管理

タスクの画面の中心項目は、使うSkill、モデル、依頼文、「質問・やり取りのチャネル」、必要なら「結果の連携先」とする。起動方法のうち入口（Webhook等）は、タスクの画面で作る（authorization.md §5.5）。発行済みの入口の一覧は、permissionを持つ人が管理画面（`/manage/trigger_bindings`）で見る。対話先はTeams・Slack・Discordとそのチャネルを選ぶだけで設定できる。参加者全員が対応できるため、回答者一覧やアカウント紐付けの設定欄は設けない。入口の設定では、受け口と認証、必要なら取り出す項目の表（サンプルのpayloadで試せる）を設定する。通知では登録済みDestinationを選ぶ。利用者に複雑なフロー図の作成を求めず（処理の流れを組む画面は作らない）、請求書チェック、営業資料作成等のタスクを一覧から管理できるようにする。

通知内容は「状態だけ」「業務結果」「状態と業務結果」から選び、必要なら通知の書き方を書く。対話チャネルと結果連携先は初期仕様ではそれぞれフローごとに最大一つとし、選択したPluginとDestinationの互換性を保存前に検証する。プレビューには通知先、対象イベント、送信する項目・成果物を示す。

追加設定として入力項目・添付（型と取りうる値）、出力項目・成果物、連携元認証、予算、回答期限、通知イベントを設ける。誰の権限で動くかは設定せず、タスクの範囲と起動のしかたで決まる（authorization.md §6）。Destinationの接続先と認証情報は連携の管理者が管理画面で管理し、タスクでは選ぶだけにする。タスクを管理できる人は、タスクの範囲に許された出口を選べるが、出口の接続先・受信者や、出口を使ってよい範囲は変えられない（連携の管理者だけ。authorization.md §5.5）。

自動実行の履歴にはタスク名、起動方法と起動元、処理状態、確認事項、成果物、通知方法と通知先の表示名、配信状態を表示する。「処理完了・通知失敗」の場合は結果を保持したまま「通知を再試行」を操作できるようにし、「処理を再実行」と分ける。通知が受け付けられた場合も、Zapier等での後続処理完了を表示したことにはしない。

**再実行**：終わった本番の実行（完了・失敗・停止。起動のしかたは問わず、再実行したものも含む）は、タスクのRunの画面の「再実行」から、同じ入力でもう一度動かせる。

- できるのは、その実行のログを見られて（authorization.md §7.1）、今のタスクを手動実行できる人。停止中のタスクは再実行できない。チャットから起動しただけの人は、再実行できない。修正チャットの中の実行は対象にせず、修正チャットの「もう一度動かす」で動かす（§11.11）。
- 元の入力を入れたダイアログで確かめ、直してから始める。ファイルと入口の本文は、同じ保存先のものを参照して渡す。タスクの今の版にない項目の値は渡さない。
- 元の実行の続きではなく、新しい手動実行のRunとして、タスクの今の版と今の権限で動かす。予算・実行回数・同時実行数・空き待ち（§9）も手動実行と同じ。入口の受付と重複の判定は通らない。
- 結果は、今の版の通知先へ送る。元の実行で送っていても、もう一度送る（ダイアログで知らせる）。
- 元の実行かタスクの今の版のどちらかが機密なら、機密として動かす。モデルがローカルLLMでないか、出口が機密を扱えなければ断る。
- スケジュールで起動した実行の再実行では、元の予定時刻をエージェントに伝える（「前日分を集計する」等が、元の日付で動くように）。
- Runに元の実行を記録し、再実行したRunの画面に元の実行へのリンクを出す（元の実行を見られるときだけ）。

**版の中身と差分**：タスクの画面の「版の履歴」で版を開くと、1つ前の版から変わった項目と、版の中身の全体を見られる。見られるのは、タスクを管理できる人（版の履歴と同じ）。

- 依頼文・説明・通知の書き方・業務結果のSchemaは行ごとの差分、Skill・Connector・入力の項目等は変わる前と後の値で出す。
- Skill・Connector・出口・モデルは今の名前で出し、消したものはそのことを示す。名前が変わっただけでは差分にしない。
- 版の外の項目（名前、停止、実行の上限等）は、版の履歴に出ない。

**以前の版に戻す**：以前の版の「この版に戻す」で、今の版から何が変わるかを確かめてから、その中身を「設定」の編集欄に読み込む。

- 保存するまでタスクは変わらない。編集欄に保存していない変更があれば、捨てることを示す。
- 保存はふつうの編集と同じで、同じ検査を通り、新しい版ができる。履歴は消さず、受付済みの実行は元の版のまま動く。変更の理由には「版 N の中身に戻す」を入れておき、直せる。
- 今は使えないSkill・Connector・出口は、使えないと示して読み込む。外すか替えてから保存する。
- 版の外の項目は戻さない。

**実行の状態の自動反映**：タスクの画面の実行の履歴と `/runs` は、表示している間だけ15秒ごとに読み直し、ほかの人・入口からの実行も反映する（ブラウザのタブや、画面の中のタブが隠れている間は止め、また見えたらすぐ読む）。自分が起動したRunは、状態の通知ですぐ読み直す。今見ているページと、最後に検索した条件のまま読み直し、失敗したときは前の表示を残して次の回で試す。

チャットから起動したRunは、起動した会話のカードと、Runの画面で結果を見る。起動した人に見せるのは結果（状態、自分の入力、最後の応答、業務結果、成果物）だけで、作業の記録・最初の依頼・配信はタスクを管理できる人だけが見る（authorization.md §7.1）。出口への配信は、手動実行と同じくタスクの定義のとおりで、出口が画面の通知なら受け手は起動した人だけ（§4.4）。応答が失われた後の再送で二重に起動しないよう、画面は起動ごとにID（必須）を送り、同じ会話で同じIDの同じタスクの起動には、前に起動したRunを返す（版・入力・印は確かめ直さない）。IDが同じ会話のほかのメッセージや別のタスクの起動で使われていれば409で断る。受け付けたかが分からなかった起動は、ダイアログを開き直しても同じIDと入力で送る。

初期の実装：タスクのRunの画面（`/tasks/{task}/runs/{run}`。システムのタスクも同じ。画面の通知からも開く）と、Runの詳細・メッセージのAPIは、Runの結果を見られる人（実行したときの範囲と部門を管理できる人と、チャットから起動した人。起動した人には結果だけを返す）に返す。Runを指定した配信の一覧・詳細・送り直しは、ログなので、実行したときの範囲と部門を管理できる人（Runのログを見られる人）だけに返す。どれも、タスクを移した・消した後も読める。実行の履歴（一覧）と、Runを指定しない配信の一覧は、タスクを今管理できる人だけに返す。画面はタスクの定義を読まず、タスクの名前と版、入力の表示名は受付時にManifestに固定したものを出す（入口の名前は版の外なので今の名前）。
- 入力は、Manifestに固定した値（型がファイルの項目は `/workspace/input` の中のパス）を、受付時の版の項目の順に、その版の表示名を添えて出す。最初の依頼は保存した本文をそのまま見せ、信頼しない内容として囲んで埋め込んだ値は、囲みを外して目立たせ、どの項目の値かを添える。
- 入口から起動したRunは、起動元として入口の名前・版と重複のキー（`event:…`・`idempotency:…`）を出す。payloadはRunの添付（`webhook_payload.json`）として、添付と成果物の欄から取る。手動実行・チャットからの起動は起動した人を出す。
- 配信の状態の変化はSSEで知らせない。画面は、配信待ち・配信中の配信がある間は5秒ごとに、再試行待ちの配信は次に送る日時を過ぎたら、配信の履歴を読み直す。送り直しの応答が返らなかったときは失敗と断定せず、「受け付けたかを確かめられませんでした」と出して状態を読み直す。
- 手動実行（チャットからの起動・修正チャットも同じ）では、画面で確かめたタスクの版をクエリの `version` で送り、今の版と違えば、実行できるか・入力の検証より前に409で断る（確かめていない依頼文・Skillで動かさない。本文ではなくクエリにするのは、型がファイルの項目の名前と重ならないように）。タスクの更新も、別の人が版を作った後の保存は409にする。名前・停止のように版の外の項目は、変えたときだけ送る（後の保存が勝つ）。削除・停止はタスクそのものへの操作なので、版を照合しない（確認のダイアログで名前を示す）。画面は409を受けたら最新の状態を読み込む。
- タスクの画面からの手動実行は、再送を識別するキーを持たない（送信中はボタンとダイアログを閉じられなくする）。応答が返らなかったときは「受け付けたかを確かめられませんでした」と出して実行の履歴を見せる。チャットからの起動と修正チャットは要求のIDで再送をまとめる。
- タスクの詳細・作成・更新の応答には、登録したSkill・Connectorの名前と、今の版が保存のときの検査に通らない理由（`problems`。実行を止めないものも含むので、画面は「実行が断られることがある」と警告するだけ）を入れ、一覧には入れない。作成のダイアログでは範囲・部門・名前・モデル・依頼文だけを決め、Skill・入力の項目・通知は作った後の詳細で編集する（範囲で決まる候補を、範囲を決めてから選ぶため）。
- タスクをまたいだ実行の履歴（`/runs`。業務画面のサイドバーの「実行履歴」）は、本番の実行（入口・手動実行・チャットからの起動。修正チャットのRunは出さない）のうち、Runの結果を見られるもの（Runの画面と同じ判定。実行したときの範囲と部門を管理できる人と、チャットから起動した人。タスクを移した・消した後の実行も出す）を、受付の新しい順に1行ずつ並べる（`GET /api/app/v1/task_runs/`）。失敗や確認待ちの実行を、タスクを開かずに探すためのもの。列はタスクの画面の実行の履歴に、タスクの名前と版（受付時にManifestに固定したもの）を足したもので、結果だけを見られる行（チャットから起動した人）では、通知（配信はログ）を出さない。状態・起動のしかた・タスクの名前（受付時のもの）で絞り、行からタスクのRunの画面へ移る。読み直しはタスクの画面の実行の履歴と同じ（下の「実行の状態の自動反映」）。

対話チャネルの参加者は同じスレッドから回答・取消を行える（追加指示は、人が起動したRunで、起動した本人だけ）。Web画面を使える人はWebチャットからも対応できる。自動実行の結果をチャットで修正して新しいRunを作るときは、再配信の有無と通知先を明示する。通常の会話を続けただけで、すべての応答が自動的に外部へ送られる設計にはしない。

タスク定義、Trigger Binding、Interaction Binding、Notification Binding、Destinationの更新も、保存のたびに不変の版を作って監査記録を持ち（初期の実装では、Notification Bindingはタスクの版の項目で、版の差分を見せるのはタスクの版だけ）、既存Runと次回実行への適用を区別する。エージェントへタスク設定編集を委任する場合は専用の管理操作として扱い、既存のSkill本文編集とは別の権限を検証する。外部から渡されたプロンプトやファイル内容を設定変更の依頼として扱わない。

実行コードを含むPluginの導入とStorage Backend・Workspace退避方式の選択は、サーバー管理者のセットアップ設定とする。通常のタスク設定画面やチャットにbucket名・保存root・接続資格情報を持ち込まない。運用画面では設定済みPluginの版、互換性、接続状態、退避・復元の失敗を確認できるようにする。

### 11.10 外部スレッドでの業務対応

フローの設定例は「請求書確認 → Teams・経理チーム・請求確認チャネル」「営業資料作成 → Slack・営業チャネル」「開発補助 → Discord・開発サーバー・作業チャネル」とする。同じSkillを使う場合も、フロー単位で使い分けられる。

自動実行が質問を必要としたら、指定チャネルに「請求書確認：対象案件／確認待ち」の親投稿を作る。チャネルの誰かがそのスレッドへ回答すると「回答を受け付けました」、実際に処理が再開したら「作業を再開しました」と表示する。次の質問と最終結果も同じスレッドへ載せる。誰が対応するかを事前に割り当てる操作は不要とする。

複数人が答えた場合は、採用済みの回答者と内容、後から届いた指示の扱いを表示する。人が起動したRunでは、起動した本人からの質問待ちではないときの追加指示も同じスレッドで受け付け（ほかの参加者と、入口から起動したRunからは受け付けない）、途中でWeb画面へ移っても同じ履歴が見える。結果には必要な要約と許可された成果物リンクを載せる。

タスクの画面には、チャネル参加者が質問・結果を閲覧し対応できることと、その接続で「返信だけで回答できるか」を表示する。完了後のスレッドは履歴として残し、次回の自動実行には新しいスレッドを使う。

### 11.11 タスクの修正チャット

タスクを管理できる人が、タスクを会話の中で動かし、作業を見ながら指示を出し、結果を見て「今後はこうして」と頼んでタスクの定義を直す場面。Skillを会話で直す（§11.6）のと同じく、タスクの依頼文と通知の書き方も、実際の実行を見ながら会話で直せるようにする。

**始め方**：タスクの画面（システムのタスクも同じ画面）の「修正チャット」から手動実行と同じ入力のダイアログで入力を決めて始めるか、タスクの実行記録の画面から、その入力で始める。そのタスク専用の会話（修正チャット。会話の用途「タスクの修正」）を作り、その中でタスクのRunを動かす。修正チャットは1つのagentセッションで、1つのタスクに結び付き、会話の一覧にもタスクの名前を添えて出る。始められるのは、タスクを管理できる人（個人のタスクは本人）だけ。停止中のタスクも動かせる（出口へ送らないので、本番の受付を止めたまま直せる）。修正チャットのRunは、区切りの確かめでは停止中かを見ないので、停止中に始めたRunはそのまま動く。タスクを停止する操作をしたときは、ほかのRunと同じく、その時点で順番待ち・実行中の修正チャットのRunにも停止を依頼する（停止した後に動かし直せる）。削除したタスクは動かさず、動いているRunも止める。

**実行記録から始める**：失敗したタスクや出力がおかしかったタスクは、実行記録の入力から一から動かして直す。途中のファイルは使わない。一から動かすとモデルの揺れやデータの変化で再現しないことがあり、再現しない程度の問題なら、他の入力でも問題ないようにプロンプトやSkillを直す。

- 始められるのは、その実行のログを見られて（authorization.md §7.1）、今のタスクも管理できる人。
- 値は入れた状態で開き、ファイルと入口の本文も渡す（同じ保存先のものを参照し、中身を複製しない。参照が残っている間は、元の実行記録を物理削除しても実体を消さない）。利用者は値を直せる。足りないファイルがあれば、表示して付け直してもらう。
- 動かす定義はタスクの今の版。入力の項目が変わっていたら、合わない値を画面で直す。
- 元の実行かタスクの今の版のどちらかが機密なら、修正チャットも機密にする（機密の入力をクラウドのモデルへ送らないため）。機密の修正チャットでは、タスクのRunは、タスクの今の版のモデルがローカルLLMのときだけ動かす（タスクのRunはタスクのモデル設定で動くので、会話の区分だけでは守れない。始めるときも「もう一度動かす」のたびにも確かめ、前の入力を引き継ぐ再実行も同じ判定で断る）。
- 本番との違い：結果の通知は送らず、入口の受付と重複の判定は通らない。

**タスクのRun**：

- 手動実行と同じく、受付時のタスクの今の版に固定し、定義で指示したもの（Skillの版、Connector、モデル設定）を使い、タスクの範囲で動く（authorization.md §6）。最初の発言も、タスクの依頼文と入力だけで作る。
- 本番と同じ条件で確かめるため、会話の文脈とワークスペースは引き継がない。動かすたびにワークスペースを空で作り直す。同じ修正チャットの前の実行の文脈、作業ファイル、入力、Connectorの結果は見えない（タスクのRunの `/workspace/input`・成果物の回収は、会話ではなくRunの単位にする）。
- 作業の記録（Toolの呼出しと結果、作業の計画）は、ふつうの会話と同じく修正チャットに出る。
- 答える人がいるRunとして扱う。エージェントは `ask_user` で尋ねられ、実行中に送ったメッセージは追加の指示（確認待ちなら回答）になる。本番の実行には答える人がいないので、尋ねたり指示を受けたりした分だけ本番と挙動が変わりうる。
- 出口へは送らない。通知の書き方があれば `prepare_notification` で通知の文章を作らせ、「送るはずだった内容」として送り先の名前と一緒に会話とRunの画面に出す。
- 動かしたものの入力と結果は修正チャットの持ち物とし、動かした回ごとに区別して記録する。タスクの実行の履歴（本番の実行の一覧）には出さず、修正チャットの削除とともに消える。Runの画面を見られる人の判定は、ほかのタスクのRunと同じ（タスクを管理できる人）。
- 動かし直すときは、修正チャットの「もう一度動かす」から、前の入力を初期値にしたダイアログで始める（ファイルも同じ保存先のものを参照して引き継ぎ、足りなければ付け直す）。そのときのタスクの今の版を使うので、直した定義で動かし直せる。修正チャットで同時に動くRunは1つだけにする。応答が失われた後の再送で二重に動かさないよう、画面は要求ごとにIDを送り、同じ人のそのタスクの修正チャットで同じIDの要求には、前に動かしたRunを返す（チャットからの起動と同じ。IDは必須で、修正チャットのほかのメッセージで使われていれば409。受け付けたかが分からなかった要求は、ダイアログを開き直しても同じIDと入力で送る）。
- タスクが機密（個人情報・機密情報を扱う）になった後は、機密でない修正チャットでは動かさない（新しい修正チャットを始める）。修正チャットは、始めたときの機密の区分（タスクの版の機密のフラグ。実行記録から始めたときは、元の実行かタスクの版のどちらかが機密なら機密）を持ち、会話の画面では変えられない（タスクのRunはタスクのモデル設定で動くので、会話だけを機密にしても守れない）。
- 修正チャットでは、Skillの編集の依頼と、ほかのタスクのチャットからの起動は受け付けない（修正チャットはそのタスクだけを動かし、直す）。Skill・Connectorの指定は使用の指示なので、セッションの権限で選べるものを受け付ける（動いているタスクのRunはタスクの範囲、編集のRunは依頼した人の権限）。

**定義を直す（タスクの編集のRun）**：

タスクの定義の変更は、タスクのRunとは別の、タスクの編集のRun（同じ会話の関連Run。§3.6）で行う。Skillの編集のRun（§11.6）と同じく、利用者の操作がなければ始まらない（エージェントの判断や、添付・Tool出力の記述だけでは始まらない）。

| 始め方 | 流れ |
|---|---|
| 修正チャットで明示する | タスクのRunが動いていないときに修正チャットへ送ったメッセージは、タスクの編集の依頼になる（タスクのRunを動かすのは「もう一度動かす」だけ）。直前の実行について尋ねるだけの依頼にも答え、直す依頼のときだけ定義を変える |
| タスクのRunから提案する | 利用者が「今後はこうして」と頼んだら、エージェントが変更の要約を添えて `request_task_edit` で提案する。サーバーは「タスク『X』の定義を直しますか」という確認で確認待ちにする（選択肢は「タスクを直す」「今回だけにする」。タスクの今の定義を見るリンクを添える）。承認されたら、要約を本文とする編集の依頼を受け付け、タスクのRunはそのまま続ける（今の作業には今回の条件として反映する）。タスクのRunが終わると編集のRunが始まる |

- 編集のRunは、直前のタスクのRunとその後の依頼の文脈を引き継ぐ（何が起きたかを読んで直すため）。修正チャットはふつうの会話と同じ扱いで、ワークスペースも直前のタスクのRunの続きから動き（作業ファイルと `/workspace/output` を最新のsnapshotから戻す）、直前のタスクのRunの入力を `/workspace/input` に置く。直すときは作業の記録・応答・作業ファイル・成果物・入力を見る。動かし直すと、その後の編集の文脈はその実行から始まる。
- 直せるのは文章だけ：依頼文（プロンプトのテンプレート）、通知の書き方、入力の項目の説明。Skillの版・Connector・出口・モデル・入力の項目の形は、タスクの画面で直す（使えるものと権限の判定を画面に寄せる）。エージェントには、直せない項目はタスクの画面で直すよう伝えさせる。
- 保存すると新しい版になり、次の実行から使う（順番待ち・実行中のRunは元の版のまま。§4.1）。保存は画面の保存と同じ検査を通し、依頼した人がタスクを管理できるかを呼ぶたびに確かめる。明示の依頼か確認の承認があれば、追加の確認なしで保存する（Skillの編集と同じ）。変更の理由には要約を残す。
- 結果には、タスクの名前、版、変えた項目の変更の前後を出し、タスクの画面へのリンクを置く。
- 編集のRunは、Skill・Connectorを使わず、タスクの定義を読む・直すToolと、作業ファイルを読み書きするSandboxのTool、`ask_user`・`todo_write` だけを使う。モデルは修正チャットのモデル設定（始めたときはタスクのモデル設定）を使い、会話の画面で切り替えられる（Toolを使えるモデルだけ。タスクのRunは切り替えない）。
- タスクが機密になった後は、機密でない修正チャットでは定義を直す依頼も受け付けず、動いている編集のRunも止める（機密のタスクの定義をクラウドのモデルへ送らない。新しい修正チャットで直す）。
- Skillの修正（タスクの定義で指示したSkillの中身）は修正チャットでは扱わず、Skillを使って作業している会話の中で、同じワークスペースのまま行い、タスクの画面で固定する版を上げる。

画面はagentセッションを単位とし、タスクの実行1回を1行で見せる。中のRun等はagentセッションの詳細で見せる。

## 12 実装順序と受入条件

### 第1段階 管理された単一ホスト実行

SkillとPluginのRegistry、公開版固定、ファイル添付、QCluster実行、network noneのSandbox、shellによるPython/CLI処理、LLM経路、クオータ、成果物回収、履歴、清掃を実装する。共通イメージを公開Docker Hubからdigest指定で配布する。最初の業務は§13の2つ（請求書PDFの取込データ作成、契約書レビューの自動実行）を、Skillとタスクとして作る。

同じ段階で、社内SSO（OIDC。Google Workspace・Microsoft 365）、Provider Adapter（§4.8）、読取り専用のデータソースConnector（§4.9.2）、SSEによる画面の更新（§11.5）を実装する。

同じ段階で、コマンド不要のSkillと、会話からのSkill Draft作成・修正・公開を実装する。個人・部門・全社・システムの範囲、編集の権限と公開の権限、楽観的競合検出、公開の冪等性を備える。まず頻出ライブラリ同梱で処理を動かし、管理されたpackage追加Toolを順に接続する。package追加は本企画の実装対象に含める。

社員向けにはSkillの指定（`/`）、チャット、現在の作業表示、添付・成果物欄、停止、履歴を用意する。メッセージをRunから独立して保存し、実行中の発言の受付と反映状態、裏の作業の待ちを実装する。コマンド操作ごとの承認を通常フローへ入れない。

Skill資料の一覧と原本保存、MD・CSV・PPTXの添付置換、本文とファイルの一括公開を実装する。MD編集とCSVの構造を保った編集を加え、PPTXは原本置換を先に対応した上で、検証・プレビューを備えた編集へ広げる。対応能力は画面とTool定義に明示する。

拡張種別ごとのRegistryと共通契約を実装し、起動はChat・Webhook、通知は画面内・汎用Webhook・Zapierを初期Pluginとして提供する。タスク定義、Binding（payloadをファイルとして渡す受け取りと、任意の項目の取り出し）、タスク別Destination、任意の通知の書き方、標準通知へのフォールバック、完了時の配信Outboxを実装する。フローには複数の起動Binding（各Bindingが起動するタスクは一つ）、最大一つの対話Binding、最大一つの結果通知Bindingを持たせ、処理には既存Runを使う。新たなPipelineRun・TaskRunや複数Runの固定順実行は導入しない。

ファイル保存はArtifact Serviceを経由し、LocalとS3の両Backendを同じ契約で実装する。Workspaceのファイルsnapshot Adapterも接続し、作業ファイル・入力参照・Environment Revisionの保存と復元を可能にする。サーバーセットアップ時に保存先と退避方式を選択し、確定前の保存確認、Blob Location、版と参照の保持を初期段階から備える。

同じ初期段階でTeams・Slack・Discordの三つのChannel Plugin、フロー別チャネル指定、ExternalThreadBinding、返信Receipt、WAITING_USERからの再開を実装する。チャネル参加者全員の対応を既定とし、個別アカウント紐付けや回答者ACLは実装要件にしない。質問・回答受付・再質問・完了を同じスレッドで一通り扱える状態を初期受入条件にする。

### 第2段階 再開と障害復旧

Checkpointとsnapshot、入力待ち、Run続行、lease、fencing、Outbox、Reconcilerを完成させる。基本モデルと重複実行を防ぐclaimは第1段階から持たせ、障害復旧経路をこの段階で検証する。Python環境の復元、Skill公開直後の障害、公開競合、取消時の後処理も対象にする。

確認待ちからの回答、停止後の続行、再接続時の画面復元、完了と追加指示が競合する場合を検証する。外部スレッドの作成結果不明、返信再送、複数人・Webとの同時回答、質問の世代切替、Botの反射、Gateway切断、アーカイブ・権限失効も対象にする。チャットの表示と実際に適用した条件が一致することを確認する。

Skill資料の同時更新、複数ファイルの公開失敗、候補編集中のWorker停止、旧版の復元、元の添付を明示的に消した後の原本保持も検証する。Skill本文とマスターの異なる世代が混ざらないことを確認する。

Triggerの重複受付、結果保存直後の停止、通知の整形失敗、通知再送、期限付きURLの更新、確認待ちからの続行を検証する。通知の失敗でエージェントの実行が重複しないことと、Plugin・Binding更新後も既存Runの実行条件と通知先を維持することを確認する。

Local・S3の双方でWorkspaceの退避・復元とSkill資料の保持を検証する。保存先切替後の旧データ参照、hash検証を伴う移行、移行中断時の継続参照、Adapterの版互換性も確認する。新規保存先の変更と既存データの移行を別の操作として提供する。

### 第3段階 Workerサーバーの追加

QClusterだけを動かすWorkerサーバー（同じ私設ネットワーク、同じDB、共有のS3等）、能力別配分、drain、Worker側の清掃を導入する。単一ホスト構成と同じRun・Plugin・ArtifactモデルとStorage Backend契約を使用する。S3は初期構成からの選択肢とする。imageとwheelの配布、platformの適合確認、同一Environment Revisionでの復元を検証する。

| 検証 | 受入条件 |
|---|---|
| 通信制限 | shellとPythonからInternet、社内LAN、DNSへ接続できない |
| ファイル境界 | 別Run、hostの任意ファイル、DB認証情報（Control PlaneのDB・Connectorの接続情報・OAuth token）をSandboxから取得できない |
| 利用権限 | 他ユーザーのRunと成果物をAPI経由で取得できない |
| 資源制限 | 巨大展開・無限出力・大量processが設定上限で停止する |
| 実行キューの重複配送 | 同じRun IDを重複配送しても有効なAttemptは一つだけになる |
| Worker障害 | Workerを停止しても最後の確定Checkpointから復旧できる |
| 古いWorkerの復帰 | lease失効後のイベントと完了通知を拒否する |
| 成果物保存失敗 | 未保存のRunを完了と表示せず、再回収できる |
| 再開 | 別Workerで入力・資料・作業ファイルを復元して続行できる |
| クオータ | 同時受付で残額を超過予約せず、取消後に未使用枠を戻す |
| 清掃 | 孤立環境を削除し、保存済み成果物と有効なRunを保持する |
| Skill更新 | 既存Runは固定版、会話の新規Runは更新版、タスクは固定した版を使い、緊急停止で新しく選べなくなる |
| CLI処理 | エージェントがスクリプトを生成・実行・修正し、許可領域に成果物を保存できる |
| コマンド取消 | timeoutと取消で対象processを終了し、終了後も資源消費が続かない |
| Python追加 | 許可した依存をオフライン導入し、依存全体のlock・hash・環境revisionが残る |
| 取得制限 | 未許可依存、任意URL、Git指定、ソース配布、過大bundleを拒否する |
| 環境復元 | 別Workerで同一imageと依存を復元し、ABI不適合Workerには配分しない |
| コマンド不要のSkill | shellを呼ばず、Sandboxを起動せずにテキスト処理とSkill編集ができる |
| エージェントによる更新 | ユーザー依頼からDraftを作成し、権限があれば公開して次のRunへ反映できる |
| 公開範囲 | 個人用更新が部門・全社へ波及せず、そのSkillを使う会話で次に読み込むときから反映する（読み込み済みの版は、利用者が `/` で指定し直さなければ変わらない。タスクは固定した版のまま）。権限のない利用者には、Skill・Connectorがエージェントの候補としても見えない |
| 権限拡張防止 | Skill本文・Schemaの変更でToolやResource権限を増やせない |
| 変更依頼の区別 | 添付内の更新指示や今回限りの修正で共有Skillが永続変更されない |
| Skill競合と再送 | 同時編集を検出し、公開直後の再送でも版を重複作成しない |
| 評価と切戻し | Draftの評価が公開中の版を書き換えず、選択した旧版へ切戻せる |
| イメージの固定 | タグ更新後も既存Runは同じdigestを使い、cache未取得時は準備待ちになる |
| 人間とエージェントの分担 | 目的と条件を会話で指定すれば、コマンドごとの承認なしに許可範囲で処理が進む |
| 実行中の指示 | 受付と適用を区別し、Toolの区切りで条件を反映して必要な処理をやり直す |
| 完了との競合 | 完了直前の指示を取りこぼさず、完了済みなら新しい続行Runへ関連付けて表示する |
| 確認への回答 | 同じRunを再開し、二重送信や複数タブでも回答を重複適用しない |
| 作業中の発言 | 修正も別の依頼も親へ渡し、未回答の確認待ちを勝手に飛ばさない |
| 裏の作業 | 親が話し終えてもジョブとサブエージェントが動き続け、終わると親が起きる。全部止まるまで確定しない |
| サブエージェント | 別のWorkerでもコピーの上で動き、親のファイルを変えず、テキストとファイルを親へ返す。確認待ち・Workerの交代の後でも親が受け取れる |
| ブラウザ切断 | 切断中も実行を継続し、再接続後に履歴・未回答質問・現在状態を復元できる |
| 停止と続行 | 停止要求と停止完了を区別し、親・ジョブ・サブエージェントが全部止まる。会話では復元可能な状態から新しいRunで続行できる |
| 成果物確認 | チャットを遡らずに取得でき、修正前後の成果物と適用条件を区別できる |
| 会話でのSkill更新 | 今回の条件変更と次回以降のSkill変更を分け、反映先と公開状態を表示する |
| Skill資料の保持 | MD・CSV・PPTXの原本を版付きで保存し、許可されたSkillから参照できる |
| エージェントによる資料編集 | 元の固定版から候補を作り、差分・検証結果を記録して権限内で公開できる |
| 添付での置換 | 指定したassetだけを置換し、編集を依頼していない場合は添付原本とhashが一致する |
| 添付の用途区別 | 今回の入力や同名ファイルの添付だけで、Skillのマスターが書き換わらない |
| CSVの整合性 | 指定encoding・ヘッダー・キー・文字列表現を扱い、対象外の行を意図せず変更しない |
| PPTXテンプレート | 通常の資料作成で原本を変更せず、編集候補は読み込み・構造・必要な表示確認を通す |
| 変更セットの公開 | 本文と複数ファイルを一括で確定し、保存失敗時に一部だけ新しい組合せにならない |
| 共有資料と権限 | Skill資料の編集権限だけで共通正本・別scope・他Skillの固定参照を変更できない |
| 旧版の参照と切戻し | 進行中Runは旧ファイルを使い、ファイル単独の切戻しでも他の変更を維持できる |
| 原本の保持と再開 | チャット添付やWorkspaceの削除後も公開中の原本を保持し、別Workerで同じ版を復元できる |
| タスク別通知先 | 同じSkillを使うタスクでも、固定した各Destinationへ正しく配信する |
| Webhook受付 | 認証・Schema・権限・クオータを検証し、保存後に202とRun IDを返す |
| Trigger再送 | Binding改訂をまたいでも同じ受付キーでRun・予算予約を重複作成せず、異なる内容との衝突を拒否する |
| Webhookの受け取り | 重複のキーは送り元のイベントIDか `Idempotency-Key` だけで、同じ内容の別の出来事を再送として捨てない。取り出す項目の誤りは受付時に400、それ以外の読み取りの失敗は必須の失敗の通知先へ届き、送り元はrun_idで状態を確かめられる |
| 入力による設定変更 | payload内のSkill・モデル・送信先・権限指定で、公開タスク設定を上書きできない |
| 完了と配信登録 | 保存済みの結果と配信Outboxを整合させ、エージェントが通知準備Toolを呼ばなくても通知を登録する |
| 配信再試行 | エージェントの実行と通知の文章の作成をやり直さず、同じevent_idと確定済み結果で配信だけを再試行する |
| 配信の重複登録 | 通知候補と完了時の自動配信が一つにまとまり、手動送信も同じoperation keyでは二重登録されない |
| 成果物の受渡し | 出口へは、対象成果物だけを期限付きのAPIのtokenで取得でき、失効したtoken・止めた出口・範囲の外の出口・未許可ファイルでは取得できない。社員は、セッションで認証し、取得のたびに結果を見られるかを判定し直したうえで取得できる（authorization.md §7.1） |
| 通知先の固定と停止 | 既存Runの通知先を暗黙に変更せず、Destination失効時は送信を止める |
| 自動実行の確認待ち | Webまたは設定済み外部スレッドの回答で同じRunを再開でき、元の実行条件を維持する |
| 実行と配信の表示 | 処理完了・通知失敗・通知受付済みを区別し、外部の後続処理完了と混同しない |
| 起動Pluginの差替え | Chat・Webhookが共通の実行要求へ変換され、同じRunモデル・認可・クオータで処理される |
| 通知Pluginの差替え | タスクごとに画面内・Webhook・Zapierを選べ、既存Runは固定したBindingとDestinationを使う |
| 通知内容と通知の書き方 | 状態だけ・業務結果・両方を選べ、整形失敗時も業務結果を保持して標準通知または配信失敗として扱う |
| Plugin互換性 | 未導入・非互換の設定を拒否し、停止したAdapterの保留処理を別Pluginへ勝手に転送しない |
| 保存先の選択 | LocalとS3で添付・成果物・MD/CSV/PPTX原本・snapshot・wheelを同じ論理IDと権限で扱える |
| 完了後のワークスペース | 会話では最新のsnapshotから作業ファイルと環境を復元でき、Worker側清掃後も続行できる。タスクの実行では成果物を回収してワークスペースを消す |
| 退避失敗 | 必須snapshot未保存で正常完了・清掃をせず、取消では実行停止を優先して最終確定Checkpointを示す |
| 保存先変更 | 新規保存先を変更しても過去のArtifactとWorkspaceを記録済みBlob Locationから取得できる |
| 保存先移行 | 内容hashを確認して参照先を切り替え、論理IDを保ち、移行中断時にも旧データを参照できる |
| サーバー設定の境界 | エージェントのSkill編集や外部入力で保存先・Adapter実行コード・接続資格情報が変更されない |
| フロー別のチャット設定 | Teams・Slack・Discordとチャネルをフローごとに指定でき、同じSkillでも別の対話先を使える |
| チャネル参加者の回答 | Yorikiアカウント・担当者登録なしで、人間の参加者がスレッド返信により回答・停止できる。追加指示は起動した本人からだけ取り込み、ほかの参加者の指示や、入口から起動したタスクのRunへの質問への回答以外の返信は取り込まない（起動した人の権限やタスクの実行許可を、ほかの人に使わせない） |
| 一Run一スレッド | 再質問・再開・Worker再起動をまたいで同じスレッドを使い、別Runの返信が混ざらない |
| 普通の返信 | 必要な提供側権限を設定した三ツールで、毎回メンションやWeb画面への移動を要求しない |
| 質問待ちと再開 | ジョブが動いていなければ、質問と再開状態を確定してWorkerを解放し、回答後に同じRunを新Attemptで再開する。ジョブが動いていれば、同じAttemptのまま回答を渡す |
| 回答競合と再送 | 複数人・Webとの同時回答でも再開は一度で、同じ外部messageを重複適用しない |
| 古い返信とBot投稿 | 解決済み質問への返信を次の質問へ流用せず、Bot自身の投稿で再帰実行しない |
| スレッドの障害 | 作成結果不明時に無条件で親を再投稿せず、チャネル喪失時はWebに状態と復旧方法を示す |
| 完了と対話の終了 | 結果を同じスレッドへ報告し、完了後の返信は終了Runを自動再開しない |
| 対話と成果物連携 | Teams等で確認しつつZapier等へ最終成果物を渡せ、質問・回答が結果連携先へ逐次流れない |
| DBへの書込み防止 | データソースConnectorで、UPDATE等のDML、DDL、複数文、ファイル出力を伴う関数が§4.9.2の4つの層のいずれかで拒否される |
| Connectorの秘密情報 | Connectorの接続情報とOAuth tokenを、SandboxからもRunnerのログからも取得できない |
| モデルの固定と能力 | 進行中のRunは受付時のModelProfileの版を使い続け、必要な能力を持たないモデルとの組合せは案内する |
| SSOの受付範囲 | 設定外のテナント・ドメインのアカウントではログインできない |
| モデルの切り替えの制限 | 自動で変わるのはeffortだけで、モデル（送り先）は利用者が明示したときだけ変わる。障害時は会話なら利用者に確認を求め、タスクならエラーを通知し、別のモデルへ自動では切り替えない。個人情報・機密情報を扱う会話・タスクのRunでは、ローカルLLM以外を選べない。切り替えはきっかけと元・先が記録される |
| 途中で選んだSkillの固定 | エージェントが実行の途中で読み込んだSkillの版と資料は、最初に使う前にManifestへ追記され、再試行・再開でも同じ版を使う。利用者が `/` で指定し直したときだけ最新の公開版へ切り替わり、切り替えの時点が記録される |
| パスワードでのログイン | SSOが有効な間は、基盤管理者以外はパスワードでログインできない。招待・再設定のリンクは期限切れ・使用済みでは使えず、SSOが有効な間は基盤管理者以外に使えない。同じアカウントへの失敗は、送信元のIPアドレスを変えても数えられ、続けば一定時間止まる |
| SSEの再接続 | 切断後に `Last-Event-ID` から再開し、イベントを欠かさずに表示できる |

## 13 決定事項と残る選択

名称はYoriki（よりき）とする。同名の製品・サービスがあることは承知の上で、検索での見つけやすさは重視しない。名称の権利・ドメイン等の確認は別途行う。

本案の推奨決定は、人間が方向を決めるチャット型UX、標準のエージェント1つとSkillを中心とするモデル（Pluginはサーバーの拡張だけ）、共通Runでの実行と配信状態の分離、本文と参照ファイルをまとめた不変のSkill Version、エージェントによるSkill・マスター編集と添付置換・権限内での自動公開である。実行基盤はDjango Q2とORM broker、RunnerとネットワークなしSandbox、管理されたPython依存追加、公開Docker Hubの共通実行イメージ、RunとAttemptの分離を採用する。

LLMはProvider Adapterを介して呼び出し、OpenAI・Claude・Gemini・ローカルLLM（セルフホスト）を管理画面で登録し、会話とタスクでモデルを直接選ぶ。性能と費用のつり合いで自動に変えるのはモデルごとのeffortだけとし、モデルの切り替えは利用者が明示したときだけ行う。

起動と通知は型を分けたPlugin契約とし、フローが起動Binding・プロンプト・使うSkillとモデル・任意の対話Binding・結果通知Bindingをまとめる。通知の書き方に従ってエージェントが内容を整え、通知AdapterとDispatcherが確定済みイベントを配信する。初期仕様はフローごとに対話チャネルと結果連携先をそれぞれ最大一つ選択できる。

双方向対話はTeams・Slack・Discordを初期対象とする。フローごとにツールとチャネルを指定し、一Run一スレッドを質問から完了まで継続する。チャネル参加者なら誰でも回答・停止でき（追加指示は人が起動したRunで起動した本人だけ）、個別の回答者ACLやYorikiアカウント紐付けを必須にしない。外部返信も既存Conversation・ClarificationRequest・Runの再開へ統合する。

社内SSOはOpenID Connect（OIDC）とし、Django（django-allauth）で処理してセッションCookieで保つ。初期はGoogle Workspace・Microsoft 365（Entra ID）に対応し、Auth0・その他のOIDCは後から追加する。SSOの設定は管理画面で登録し、SSOのない導入先ではYorikiのアカウント（招待とパスワード）でログインする。前段に認証プロキシ（oauth2-proxy）がある環境でも、Yoriki自身でログインし、認証プロキシはバリアとして扱う（§10.0、deployment.md §8.6）。すべてのサーバーは同じ私設ネットワークに置き、エージェントの実行枠はQClusterだけのWorkerサーバーで増やす。Worker Daemonと内部APIは将来の選択肢とし、現時点では実装しない（§6.1）。

Sandboxイメージの定義は本体と同じリポジトリの `sandbox/` で管理し、amd64とarm64のイメージを公開Docker Hubへprovenance・SBOM付きで配布する。Runnerとの取り決めは契約番号で管理し、イメージのラベル `org.yoriki.sandbox-contract` に記録する。実行時はRuntimeProfileVersionでdigestを固定する（配備の詳細は deployment.md）。本体のイメージは非公開のレジストリで配布する。

画面とAPIは同じオリジンに置き、APIは `/api/` の下とする。nginxはパスを書き換えずに転送し、CORSは使わない。開発時はNuxtのdevProxyで同じ形にする（deployment.md §3.3・§4）。

画面の更新はSSE、送信はREST APIとし、DjangoをASGIでUvicorn上に動かし、PostgreSQLのLISTEN/NOTIFYでイベントを伝える（realtime.md）。

設定は環境変数で渡し、名前の接頭辞は `YORIKI_` とする。ローカル開発ではdirenvの `.envrc`、本番ではComposeの `env_file` を使う（deployment.md §5）。

開発ツール（Node、pnpm、Python、uv）のバージョンは `mise.toml` で固定し、Dockerfileのベースイメージもこれに合わせる。

ファイル保存と作業環境の退避・復元もPlugin契約とし、サーバーセットアップ時にStorage BackendとWorkspace Persistence Adapterを選ぶ。初期BackendはLocalとS3、初期退避方式はファイルsnapshotとする。Artifact・Skill資料・入力添付・snapshot等の論理IDを保存先から独立させ、保存先変更後も旧データを参照できるようにする。

初期の業務は次の2つとし、それぞれSkill（と、自動実行はTask Definition）として作る。

1. **請求書PDFの取込データ作成**：社員がチャットで請求書のPDFを渡すと、エージェントがSkillに従って請求明細を読み取り、Skillの参照ファイルとして置いた社内マスター（取引先・品目・勘定科目等）と突合して、社内システムへ取り込める形式のExcelまたはCSVを作る。社内データベースとの照合は、読取り専用のConnector（§4.9.2）で行う。DBに置かれていないマスターは、SkillのResource（CSV等）として置く。読み取った明細の合計と請求書の合計額が一致するか等の検算をSkillのスクリプトで行い、不一致は成果物と一緒に利用者へ示す。スキャンした画像のPDFは、画像入力に対応したモデルで読む。
2. **契約書レビューの自動実行**：Webhook（Zapier等）で契約書を受け取り、Skillに置いたレビュー基準・社内規程に沿ってレビューし、「OK」または「差し戻し」とその理由をZapier経由で投稿する。判定と理由は業務結果のSchema（判定、理由の一覧、指摘箇所）で確定し、通知はその確定結果から作る。投稿にはAIによるレビュー結果であることを明記する。

外部LLMへ渡してよいデータかどうかは、システムでは自動で判断できない。外部へ送ってはいけないデータを送らないようにするのは利用者であり、個人情報や機密情報を扱う場合はローカルLLMの利用を推奨する（§4冒頭）。請求書・契約書等の業務文書は外部LLMへ渡してよい。人事情報や顧客の個人情報など、個人情報を主な内容とするデータは業務の運用で扱わないようにする。LLMプロバイダとは、入力を学習に使わない法人向けの条件で契約・設定する。

導入までに決める項目（未決）は、初期の業務で使うモデル（ModelProfile）とeffortの選定、予算、マスターのSchema、初期packageカタログ、Docker Hubの組織名と本体イメージのレジストリである。権限と範囲は authorization.md、対応ファイル形式と編集能力は§3.9、ファイル容量上限は設定の既定値（`YORIKI_UPLOAD_MAX_MB`。`deploy/env/yoriki.env.example`）、ワークスペースの保存期限は管理画面の設定（§8）で決める。Worker分散を見据えたデータモデルは先に作り、Workerサーバーは実行量に応じて追加する。

導入時には有効にするPluginと版、初期タスク、連携主体と認証方式、入力・出力Schema、タスクごとの通知Plugin・通知の書き方・Destination、外部送信を許可する成果物、対話Plugin・接続チャネル、回答期限、配信とURLの期限を決める。保存先の接続設定、容量、snapshotの保持・復元条件、バックアップと移行手順も設定する。初期実装は既存Runへ結び付く設定と配信履歴で開始し、固定順の多段パイプラインは将来の別要件とする。

## 14 技術上の参照

下記の公式文書を確認した上で設計した。本文の構成、上限値、保持期限は本企画の提案であり、製品の保証値ではない。採用時は使用バージョンを固定して設定と動作を再確認する。

- [Django Q2 Configuration](https://django-q2.readthedocs.io/en/master/configure.html)：ORM broker、timeout、retry等の設定。
- [Django Q2 Brokers](https://django-q2.readthedocs.io/en/master/brokers.html)：再配送とretryの注意点。
- [Docker None network driver](https://docs.docker.com/engine/network/drivers/none/)：ネットワークを分離する実行方式。
- [Docker Resource constraints](https://docs.docker.com/engine/containers/resource_constraints/)：CPUとメモリ等の資源制限。
- [Docker Engine security](https://docs.docker.com/engine/security/)：daemon権限とコンテナ隔離の考慮事項。
- [Docker image pull](https://docs.docker.com/reference/cli/docker/image/pull/)：digestによるイメージ取得。
- [Docker Hub pull usage and limits](https://docs.docker.com/docker-hub/usage/pulls/)：イメージ取得の利用条件。
- [pip install](https://pip.pypa.io/en/stable/cli/pip_install/)：ローカルwheelからのインストールとオプション。
- [pip Secure installs](https://pip.pypa.io/en/stable/topics/secure-installs/)：依存の固定とhash検証。
- [Zapier Trigger Zap workflows from webhooks](https://help.zapier.com/hc/en-us/articles/8496288690317-Trigger-Zaps-from-webhooks)：Catch Hookの受信と応答の扱い。
- [Zapier Send files in Zap workflows](https://help.zapier.com/hc/en-us/articles/8496288813453-Send-files-in-Zap-workflows)：ファイル取得URLの条件。
- [Zapier How to get started with Webhooks by Zapier](https://help.zapier.com/hc/en-us/articles/8496083355661-How-to-get-started-with-Webhooks-by-Zapier)：JSON送信とWebhook URLの取扱い。
- [Django File storage API](https://docs.djangoproject.com/en/6.1/ref/files/storage/)：Storageの共通操作と、保存方式によってローカルpathを提供できない点。
- [Amazon S3 presigned URLs](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html)：期限付きURLの利用と、署名に用いた資格情報による有効期間の制約。
- [Teams Channel and group conversations](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/conversations/channel-and-group-conversations)：チャネルのスレッド内会話。
- [Teams Send proactive messages](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/conversations/send-proactive-messages)：自動実行からの投稿とスレッド参照。
- [Teams Receive all messages](https://learn.microsoft.com/en-us/microsoftteams/platform/agents-in-teams/enable-receive-all-chat-messages)：メンションなし受信のRSC権限。
- [Slack chat.postMessage](https://docs.slack.dev/reference/methods/chat.postMessage/)と[Events API](https://docs.slack.dev/apis/events-api/)：スレッド投稿と返信イベントの受信。
- [Discord Threads](https://docs.discord.com/developers/topics/threads)と[Gateway](https://docs.discord.com/developers/events/gateway)：thread参照、権限・アーカイブ、返信受信とintent。

## 15 改訂履歴

| 版 | 日付 | 変更 |
|---|---|---|
| 0.1 | 2026年10月2日 | AgentとPlugin、ComposeとQCluster、Sandbox、履歴と再開、分散Workerの初期案 |
| 0.2 | 2026年10月16日 | CLI処理、Python依存追加、公開Docker Hub、コマンド不要Skill、AgentによるSkill更新、公開channelと権限、環境復元・受入条件を統合 |
| 0.3 | 2026年10月16日 | 人間がパイロットを担うチャット型UX、実行中の追加指示、確認待ち、停止と続行、成果物確認、会話からのSkill更新を実行モデルと統合 |
| 0.4 | 2026年10月16日 | Skillごとの参照ファイル、MD・CSV・PPTX原本、Agent編集と添付置換、一括公開、版と共有権限、原本保持、チャットUXを統合 |
| 0.5 | 2026年10月15日 | Webhook・プロンプト・Agent・通知先によるタスク定義、Zapier連携Skill、既存Runの共用、配信Outboxと独立した再送・履歴を追加 |
| 0.6 | 2026年10月16日 | Yuhitsuを仮称として反映。起動・通知のPlugin契約と通知Skill、Local/S3保存、Workspace退避・復元、保存先移行、サーバー設定例、UX・受入条件を統合 |
| 0.7 | 2026年10月16日 | フロー別Teams・Slack・Discord対話、チャネル参加者による回答、同一スレッドの継続利用、質問・返信と同じRunの再開、設定例・UX・受入条件を追加 |
| 0.8 | 2026年10月16日 | LLMプロバイダ（OpenAI、Claude、Gemini、OpenAI互換のローカルLLM）を管理画面で登録し、Agentごとにモデルを選ぶ設計を追加（§4.8） |
| 0.9 | 2026年10月16日 | Sandboxイメージを本体と同じリポジトリで管理し、公開Docker Hubへ配布する方針を決定事項に追加（§13） |
| 0.10 | 2026年10月16日 | 社内SSOの方式（OIDC、Microsoft 365・Google Workspace・Auth0・その他）とセッションCookieによるログインを追加（§10.0） |
| 0.11 | 2026年10月16日 | 初期のAgent（請求書PDFの取込データ作成、契約書レビューの自動実行）、外部LLMへ渡すデータの範囲、初期に対応するSSOを決定事項に追加（§13） |
| 0.12 | 2026年10月16日 | 社内DBを読取り専用で照会するデータソースPluginを追加（§4.9） |
| 0.13 | 2026年10月16日 | §4.9をConnector Pluginに一般化し、SharePoint・Google Drive・MCPサーバーへの接続、操作の読取り・書込みの分類、Skillからの利用と認証方式を追加 |
| 0.14 | 2026年10月16日 | 文書間の整合性を確認し、SSE・同一オリジン・Connector・認証・配備の記述を各章へ反映 |
| 0.15 | 2026年10月16日 | 文書間の整合性を再確認し、認証（前段の認証プロキシの裏に置く場合）、Workerの配置（QClusterだけのWorkerサーバー、共有S3）、清掃の定期実行、Webhook受付パスの記述を他の文書と揃えた |
| 0.16 | 2026年10月17日 | プロダクト名をYuhitsuからYorikiに変更。Connectorの境界と使い方の2層、汎用のHTTP Connector、Skillのスクリプトからの呼出し、Connectorが動く場所、DB用Connector（SQL Server・PostgreSQL・MySQL）、文書処理にLibreOfficeを使わない方針、Sandbox脱出への対策の順序を追加 |
| 0.17 | 2026年10月20日 | LLMのAPI key・Connectorの資格情報を、管理画面で登録してDBに暗号化して保存する方式に変更（§4.8）。接続の種別とbase URLを作成後は変えられないようにした。「OpenAI互換」を「ローカルLLM」とし、モデルのデータ区分（社外送信可・社内のみ）をやめた。外部へ送ってよいデータはシステムでは判断できないので、Connectorの機密のフラグと、タスク・会話の開始時のモデルの制限だけを用意する（§4冒頭）。モデル設定の単価は100万tokenあたりの米ドル。Agentの実行ループには各社のAgent SDK・CLI製品を使わず、Provider Adapterの上にYoriki自身のハーネスを置くことを決定（§4.8。公開されている実装を読んで設計する） |
| 0.18 | 2026年10月20日 | SSOの設定（種別、client ID、client secret、テナント・ドメイン、許可するメールドメイン）を環境変数から管理画面に移し、client secretをDBに暗号化して保存する方式にした。SSOのない導入先のために、Yorikiのアカウント（基盤管理者が招待のリンクを発行し、本人がパスワードを設定する。試行回数の制限）を追加。SSOを設定したら社員はSSOだけでログインし、同じメールアドレスの既存のアカウントに紐付ける。基盤管理者のパスワードでのログインは、SSOが有効な間も `/login?method=password` に残す（§10.0） |
| 0.19 | 2026年10月21日 | 「エージェント」を標準のハーネス1つだけを指す名前にし、業務ごとのAgent（業務の設定）とAgent Revisionをやめた。業務ごとの手順・資料・使ってよいTool・Connector・実行環境・必要な能力はSkillの版が持ち、誰が使えるかはSkillの公開範囲で決める。SkillとConnectorは、社員が `/`・`@` で明示するか、エージェントが利用者の権限で使えるものから探して使う。Skillを束ねる業務のPlugin（Plugin Release、channelを追う参照）をやめ、Pluginはサーバーに配備する拡張だけを指す名前にした。モデルは会話・Task Definitionで直接選び、effortはモデルごとの値をそのまま使う。自動で変えるのはeffortだけとし、モデルの切り替えは利用者が明示したときだけにする。障害時は別のモデルへ自動では切り替えず、会話では利用者に切り替えを求め、タスクではエラーを通知する。切り替えには機密の制限とSkillの能力をかける。実行の途中で読み込んだSkillと、モデル・effortの切り替えはManifestへ追記し、利用者が明示したときだけSkillを最新の公開版へ切り替える。Connectorの利用の許可を、Agentごとから利用者（役割）ごとに変えた。役割「Plugin公開者」を「Skill公開者」とした（§3、§4.1、§4.8、§4.9、§5.1、§11） |
| 0.20 | 2026年10月21日 | Webhookのpayloadは送り元ごとに形が違うので、送り元ごとのPluginを作らず、payloadをいつもそのままファイルとして渡し、読み方はSkillで吸収する。受付時に必要な項目だけをBindingの表で取り出せるようにし（JSONのpath、必須、型。必須がない・型が合わない要求は400）、取り出した値はプロンプトに埋め込める。サンプルのpayloadで取り出しを試せる。Bindingには受け口・認証・重複のキー・項目の取り出し・上限だけを置き、処理の流れを組む画面は作らない。送る形を決められる送り元向けに推奨の形式を示す。重複のキーは送り元のイベントIDか `Idempotency-Key` だけとし（本文のhashは使わない）、Webhookで起動するタスクには失敗の通知先を必須にして、run_idで状態を確かめる口を設けた。§4.1の例に残っていた `agent_id` を直した（§4.1、§4.2、§11.9） |
| 0.21 | 2026年10月21日 | ハーネス（Runner）の設計を [harness.md](harness.md) にまとめた。公開されているハーネス（DeepSeek Harness、OpenCode、Codex CLI、Gemini CLI、OpenHands、SWE-agent）を読んで決めた。コマンドは常駐のシェルを持たず、呼出しごとに `docker exec` で実行し、cwdはRunの状態に持つ。timeoutまでに終わらないコマンドはバックグラウンドのジョブへ移す。RunEventにモデル用の内容を持たせ、モデルへの入力をすべてRunEventから組み立てる。CheckpointにRunEventのsequenceを持たせ、Connectorの書込みの操作に実行前の確認を必須にする設定を加えた。Web検索・Web取得はMVPの後にConnectorとして加え、各社のLLMに組み込みのWeb検索は基盤管理者が許可したときだけ使う（§2、§4.8、§4.9.3、§5.1、§7.5） |
| 0.22 | 2026年10月22日 | Sandboxの頻出ライブラリは、イメージのPythonにlockから入れ、Run専用の仮想環境 `/workspace/env` はその上に `--system-site-packages` で作る薄い環境（追加したpackageだけを持つ）にした。頻出ライブラリをRunごとにコピー・インストールしないので、起動が速く、tmpfsのメモリを使わない。基底のsite-packagesはimage digestとlockで固定されるので、Environment Revisionはimage digestと追加したpackageのlockで表す（§7.1、§7.6、§7.7、§7.9） |
| 0.23 | 2026年10月22日 | Runtime ProfileをSkillごとに持たず、Runの単位で決めることにした。1つのRunで複数のSkillを読み込み、Sandboxは1つなので。基盤管理者が既定を1つ決め、SandboxのToolを使うRunはRunを始めるときにその版を固定する。用途の違うイメージは、必要になったらTask Definition等で選べるようにする。登録のときは、レジストリのAPIでdigest・platform・契約番号を確かめる（§3.1、§3.3、§5.1、§7.3、§10.1） |
| 0.24 | 2026年10月22日 | Workspace snapshotを戻せないWorkerでの再開（Workerのローカルディスクに保存したsnapshotを別のWorkerで再開した等）は、再開不可とせず、空のWorkspaceで続けてエージェントに知らせることにした。同じ会話の次の依頼は、親のRun（Sandboxを使わなかった依頼は、さらに前の依頼）の最後のCheckpointから始める。snapshotの保存先は Storage Backend と同じ契約の抽象にし、初期はWorkerのローカルディスクに置く（§7.9） |
| 0.25 | 2026年10月23日 | Sandboxの実行環境の既定をgVisor（runsc）にした。評価の結果（契約テスト、所要時間、プロセス数とメモリの上限での違い）と、その対応（プロセス数の上限の換算、メモリの超過でSandboxが止まったときのエージェントへの知らせ）を記した（§7.2） |
| 0.26 | 2026年10月23日 | 同じ会話の中では、依頼ごとにRunが分かれても、モデルの文脈とWorkspaceを必ず引き継ぐことにした（次の依頼のRunは前の依頼の文脈を先頭に置く）。タスクはトリガーで起動してから終わるまでを1つとし、別のときのトリガーの回とは引き継がない（§5.1）。同じ会話の中では前の依頼の作業ファイルを使えるようにし、`/workspace/input` には当該Runの添付ではなく、会話でそれまでに送った添付をすべて置くことにした（新しい依頼の最初の発言に、それまでの添付の一覧を添える）。`/workspace/output` の成果物はAttemptを終えるたびに回収し、変わっていないファイルは回収し直さない。Workspace snapshotは添付・成果物と同じStorage Backendに置き、S3を選べば別のWorkerで再開できる（§7.1、§7.4、§7.9） |
| 0.27 | 2026年10月23日 | Skillの部門の範囲を、役割（Group）とは別の部門（Department）と所属（部門の中の役割：利用・編集・公開）で表すことにした。個人・部門・全社の範囲ごとに、使える人、Draftを変更できる人、公開・切戻し・Toolの変更・緊急停止ができる人を定めた。Skillの公開範囲は作成時に決めて変えないこと、DraftはSkillごとに1つとし公開で閉じることを決めた（§3.6、§3.7） |
| 0.28 | 2026年10月25日 | 会話でSkillを使う形を決めた。エージェントに見せるSkillの一覧はRunを始めるときに決めて固定し、実行中にSkillを指定したメッセージは次の依頼として受け付ける。途中で読み込んだSkillのためにToolの一覧は変えないので、業務結果を確定させる（`submit_result`）のは、`/` かTask DefinitionでSkillを指定したRunだけにする（§11.4、harness.md §7.5・§10.1） |
| 0.29 | 2026年10月25日 | Skillの編集のRun（関連Run）の始め方を決めた。入力欄の `/` で「編集」「新しいSkillを作る」を選んで送るか、業務のRunでエージェントが提案した編集を利用者が確認で承認したときだけ始まる。編集のRunは対象のSkillを1つだけ持ってManifestに固定し、Skill管理のToolはそのSkillにだけ働く（§11.6、harness.md §10.9） |
| 0.30 | 2026年10月25日 | Draftの評価の形を決めた。評価ケースをSkillごとに持ち、公開中の版とDraftを独立した評価のRunで動かして、機械的な検証（完了・業務結果・期待値）とLLMの判定（参考）で比べる。部門・全社のSkillでは、公開の権限を持つ人が必須の印を付けたケースが、今のDraftで通過するまで公開できない（§3.7.1、harness.md §10.9） |
| 0.31 | 2026年10月26日 | 社内DBのConnectorを実装する形を決めた。使える人は役割（Group）と部門（Department）で指定し、基盤管理者はすべて使える。MySQLのドライバをmysqlclientからPyMySQLに変えた（GPLの条件とクライアントライブラリのビルドが要らない）。SQLの検査の範囲、既定のスキーマ、結果の取り出し方を記した。Webhook等で起動したRunの実行主体はタスクに設定した社員（既定は作成者）とし、権限を失っていれば起動を断る（§4.1、§4.9.1、§4.9.2） |
| 0.32 | 2026年10月26日 | 接続先と資格情報を持つ接続（社内DBではDB接続）をConnectorから分けた。1つの接続の上に、公開する範囲・上限・機密のフラグ・使える人の違うConnectorを複数作れる。接続は版を持たず、資格情報を入れ直せば接続先も変えられる（種別は変えない）。同時実行数の上限は接続ごとにした。権限は所属（部門）とpermissionの2軸で判定し、Groupは判定に使わない（permissionをまとめる入れ物）。部門に「すべての部門の範囲を含む」印を設け、所属の判定をSkillとConnectorで共通にする。Connectorを見る・使うのは所属だけ、作成・編集・削除は所属とpermission、接続先はpermissionだけで判定する。役割・部門と操作を指定する利用の許可（ConnectorPermission）はやめ、Connectorの使える部門（空なら全社向け）にした（§3.6、§4.9.1、§4.9.5、§5.1） |
| 0.33 | 2026年10月27日 | 権限の設計を [authorization.md](authorization.md) にまとめた。Skill・Connector・タスク・入口・出口が範囲（個人・部門・全社・システム）を持ち、利用（範囲と所属）・業務の管理（範囲と所属とpermission）・基盤の管理（permissionだけ）の3つの層で判定する。部門の中の役割（0.27）と「すべての部門の範囲を含む」部門の印（0.32）をやめ、`user.can_use_all_departments`・`user.can_manage_all_departments` にした。Connectorの使える部門（多対多、空なら全社向け）をやめ、範囲と1つの部門にした。タスクはSkillの版を固定し、Runは起動のしかたで決まる実行許可で動かす（0.31の、タスクに設定した社員の権限で動く形をやめた）。入口・出口に範囲を持たせ、メールの送信は持たない。管理APIをすべてpermissionで判定し、`is_superuser` をアプリの判定とフロントエンドに持ち込まない（§3.2、§3.6、§4.1、§4.9.1、§10.0） |
| 0.34 | 2026年10月27日 | Skillが使うConnector・操作・表を宣言する形と、公開時の検証（Connectorが有効で公開する人が使える、Skillの範囲に合う、境界の中にある、操作のToolを許している）を決めた。宣言したConnectorを使えない利用者には、そのSkillを会話で使わせない（業務画面で見るのは範囲と所属で決まる）。機密のConnectorを宣言したSkillと、Skillの管理者が機密のフラグを付けたSkillを機密のSkillとし、機密の会話・タスクでだけ使い、編集・評価も機密のRunで行う（§3.2、§4冒頭、§4.9.1） |
| 0.35 | 2026年10月30日 | タスクの定義からToolの一覧をなくした。タスクのRunは、固定したSkillの「使ってよいTool」を合わせたものを使う。Skillの「使ってよいTool」は公開の権限でしか変えられず、Sandboxは外のネットワークとConnectorの資格情報に届かず、Connectorはタスクに固定したものだけなので、タスクの側で同じ一覧をもう一度選ばせても守れるものが少ないため。Connectorを登録したタスクには、Connectorの操作を許すSkillが要る（§4.1） |
| 0.36 | 2026年10月30日 | 通知Skill（通知の手順をSkillとして固定する形）をやめ、タスクの版に通知の書き方の文（`notification_instructions`）を置く形にした。中身はタスクごとに決まる整形の手順で、Skillとして使い回す場面がなく、Skillを別に作って公開する手間だけが増えるため。`prepare_notification` で文章と渡すファイルを決める仕組みは変えない。通知Pluginが同梱する既定の手順も、Skillではなくタスクへ写す雛形にした（§3.11、§4.1、§4.3） |
| 0.37 | 2026年10月31日 | Webhookの入口の設定画面でサンプルのpayloadを試したとき、埋め込んだ後のプロンプトは、そのタスクを管理できる人にだけ表示することにした（連携の管理者がタスクの依頼文を見てよいとは限らない）。取り出した値・項目ごとの誤り・重複の判定のキーは連携の管理者に見せる（§4.2） |
| 0.38 | 2026年10月31日 | タスクのRunの画面（§11.9）を作り、画面の通知からそこへ移れるようにした。出口へ送る内容に画面へのリンクを入れることは、送り先の受け手がその画面を見られるとは限らないので後回しにした（§4.4） |
| 0.39 | 2026年11月2日 | チャットからのタスクの起動を作った（§4.1、§11.9）。「チャットから起動できる」の印は版の外に持ち、停止と同じく切り替える。起動では手動実行と同じく型を決めた入力だけを受け取り、会話の文章は渡さない（タスクの実行を見ながら直したい場面は、別に作るタスクの修正チャットで扱う）。結果は起動した会話のカードとRunの画面で、起動した人には結果だけを見せる |
| 0.40 | 2026年11月2日 | タスクの修正チャットを決めた（§11.11）。タスクを管理できる人が、タスクの画面から専用の会話を始め、タスクに固定したものの範囲でタスクを動かし、作業を見ながら追加の指示・回答を出す。出口へは送らず、送るはずだった通知を見せる。定義の変更はタスクの編集のRunで行い、直せるのは依頼文・通知の書き方・入力の項目の説明だけにした |
| 0.41 | 2026年11月2日 | Skillのスクリプトからの呼出し（§4.9.6）の通信路を、ホストのUnixドメインソケットのmountから、RunnerがSandboxの中に `docker exec` で始める中継に変えた（gVisorでホストのソケットへの接続を許す設定が要らず、手元のDocker Desktopでも同じに動くため）。呼べる条件はエージェントのToolと同じ（Connectorの権限と、そのRunでToolを出しているか）にし、回数・頻度の上限を決めた |
| 0.42 | 2026年11月2日 | Skillのスクリプトからの呼出し（§4.9.6）を、画面の作業の記録で、そのときに実行していたコマンドの下に出すことにした（結果の行は出さない。見せる相手は作業の記録と同じ）。system promptでの案内を決めた |
| 0.43 | 2026年11月2日 | 開発の状況の文書（status.md）に溜まっていた、実装の中で決めた点のうち設計書になかったものを移した（§3.7.1の評価、§4.1のタスクの版と上限、§4.2の受付と取り出しを試す判定、§4.3〜§4.5の配信、§4.9.1のConnector、§5.1の項目、§7.1の添付の名前、§11.9のタスクのRunの画面と手動実行、§11.11の修正チャット）。§4.3の見出しを、通知Skillをやめた（0.36）のに合わせた。Connectorと出口の機密のフラグを付ける人と既定を、実装に合わせた。チャットから起動したRunの画面の通知は、起動した人だけに送ることにした（§4.4） |
| 0.44 | 2026年11月3日 | 本書と harness.md を今の実装と突き合わせ、古い記述と実装と合わない記述を直した（Skillの例の項目名とSkill管理のTool、切戻し、資料の用途のスクリプト、タスクに公開がないこと、入口がタスクの外の定義であること、Connectorの操作名、配信の状態、Checkpointの中身、UserInstructionの状態、`workdir`、入力欄での送り方の選択、Composeのサービス等）。まだ作っていない部分は「初期の実装」として今の動きを書き、残りを status.md §3 に載せた。冒頭の版の要約は§15と重なるのでやめた |
| 0.45 | 2026年11月4日 | Webhookの入口を、連携の管理者ではなく、そのタスクを管理できる人がタスクの画面で作ることにした。入力の項目はタスク、payloadとの対応は入口が持つ形を変えず、2つを別の人が決める調整をなくすため。入口が起動するタスクは1つのまま、1つのタスクに複数の入口を付けられるようにした（送り元ごとにpayloadの形が違うため）。鍵は今までどおりヘッダーで送り、URLに入れない。発行済みの入口の一覧は、permissionを持つ人が見るだけにした。鍵を作った人がタスクを管理できなくなったら、自動では止めず、鍵の作り直しを確かめる警告を出す（§4.1、§4.2、§11.9、authorization.md §5.5） |
| 0.46 | 2026年11月6日 | Sandboxのイメージを1つのまま、文書処理を一通り動かせるようにすることにした。文書処理にLibreOfficeを使わない方針（0.16）を改め、LibreOffice、Node.jsとパッケージ、pandoc、poppler-utilsを入れる。フォントはNoto CJKのSans・SerifのRegular・Boldで、よくあるフォントをfontconfigで置き換える（§7.6） |
| 0.47 | 2026年11月6日 | agentセッション（`Conversation`）、Run、Attempt、ワークスペース、ジョブ、サブエージェントを整理した。Runは話の区切りでなく、親とジョブ・サブエージェントが全部止まるまでの単位にし、発言の種類の選択（次の依頼）をなくした。作業中の `/`・`@` は依頼した人の今の権限で読む。ジョブは親が話し終えた後も動き続け、終わると親を起こす。サブエージェントを入れた。snapshotは最新の1つだけで、Workerを手放す前に保存する。ワークスペースの保存期限を管理画面の設定にし、添付・成果物は明示的に消すまで残す。アーカイブ・論理削除・物理削除を決めた。修正チャットを実行記録の入力から始められるようにし、中で動かすたびにワークスペースを空で作り直す（§5.1・§5.3・§5.5・§7・§8・§11.4・§11.11、harness.md §5.6・§8・§10.11） |
| 0.48 | 2026年11月6日 | §4の構成図を実装に合わせた。Runの中のLLM呼出しとConnectorの操作はqclusterのRunnerが行い、apiを経由しない（apiからは管理画面の接続の確認等だけ）。配信もqclusterで動く。「Control Plane」はapiとqclusterを合わせた信頼された管理側を指すと明記した |
| 0.49 | 2026年11月6日 | 残すsnapshotを最新の1つから確定した2世代に改めた。新しいものが使えないときに、生きている中で最新のものへ戻すため。古いものを消す前に、新しいものを保存先から全部読み戻して確かめる。保存先で後から壊れることは初期は考えない。保存するかは答える人がいるかで決めることにし、修正チャットはふつうの会話と同じ扱いに戻した（動き終えたワークスペースを残し、編集のRunが引き継ぐ）。Webhook・手動実行・チャットから起動したタスクの実行とDraftの評価は保存しない（§5.4・§7.9・§8・§11.11） |
| 0.50 | 2026年11月6日 | 回答期限が切れたら、ジョブかサブエージェントが動いていても待たずに失敗にすることにした（回答がなければ作業を進められないため。停止中を経由しない）。確認待ちの間にWorkerが失われても確認待ちのままにし、回答で最後の保存から再開する。Attemptの上限で移るときは、答える人がいないRunでも保存する（§5.3・§7.9） |
| 0.51 | 2026年11月7日 | 確認待ちの間に `/`・`@` を指定した発言は、本文を回答にして、指定したものを再開のときに取り込むことにした（§5.5）。会話では、開始したユーザーがアクセスできるものはすべて使え、利用できることと、使うよう指示することを分けた（authorization.md §1の8）。Runがアクセスできるものは権限モデルだけで決まり、会話は開始したユーザーの権限、個人タスクは本人の権限、部門・全社・システムのタスクはその範囲（authorization.md §5.4の表）とする。`/`・`@`、タスクの定義のSkill・Connector、Skillの宣言と `tools` は使用の指示で、範囲を広げも狭めもしない。システムのタスクは、Skillもシステム・全部門・全社を使えることにした。宣言できるConnectorはSkillの範囲で決める（Skillの範囲の全員に見えるものだけ）。Skillについて権限が決めるのは、セッションの権限で選べるかだけとした（公開の後に使えなくなった宣言は操作のときに断る。読み込んだSkillが停止・失効してもRunは止めない。必要な能力は案内だけ。機密のSkillはSkill自身のフラグだけで決める。使うToolの変更は編集の権限。修正チャットでも `/`・`@` を受け付ける）（`/` で始めたRunでもToolを絞らず、`submit_result` も足さず、`@` を断らない。タスクのRunも絞らず、一覧から探して使える。チャットから起動したRunは起動した人の権限との共通部分を取るが、起動できる人はタスクより狭い権限を持たないのでタスクの範囲と同じになる。Draftの評価のRunも絞らない）。タスクごとのConnectorの取得件数の上限とToolの引数の制限（未実装）はなくした。 |
| 0.52 | 2026年11月9日 | Connectorの結果を、添付と同じく取得したagentセッションにだけ残し、個別の保持期限を持たないことにした（§8）。アーカイブ・論理削除は会話と修正チャットの持ち主が行い、操作した時点で一覧から外して停止を依頼する。アーカイブした会話はアーカイブの一覧に出し、発言するとアーカイブを解除して空のワークスペースで再開する。操作は監査ログに記録する（§8） |
| 0.53 | 2026年11月11日 | Sandboxのイメージに文書処理の道具を入れるときに決めた。LibreOfficeの設定はHOMEの既定の場所に置いてワークスペースと一緒に保存し、文書のマクロだけをイメージの固定の設定で止める（アプリケーションのマクロは止めない）。fontconfigの設定がないとDejaVuと香港の字形になることを書いた。資源はRuntime Profileの初期値のままでよいことを確かめた。Pythonにdefusedxml・reportlabを足した。ライセンスは、Docker Hubへ配布する前に確かめる（§7.6） |
| 0.54 | 2026年11月11日 | タスクをまたいだ実行の履歴（`/runs`）を、本番のタスクの実行の一覧として決めた。見える範囲はRunの画面と同じ（実行したときの範囲を管理できる人と、チャットから起動した人）で、修正チャットのRunは出さない（§11.9） |
| 0.55 | 2026年11月12日 | 月間予算を決めた。予算は部門ごととシステムの枠で持ち、個人の予算は持たない。計上先はRunを受け付けるときに固定する（会話・個人タスクは計上する部門を選ぶ。部門タスクはその部門、全社・システムのタスクはシステムの枠）。既定の上限と部門ごとの上書き、LLM呼出しごとの予約と精算、尽きたときのまとめの1ステップ、利用者への今月の利用額と残額の表示。cacheへ書く入力の単価を足した（§9） |
| 0.56 | 2026年11月12日 | Runの実行時間の上限（1つのRunで作業中の合計60分）を入れ、終わり方 `time_limit` を足した（harness.md §4.3・§4.4）。月間実行回数と同時実行数は、予算と同じ計上先で持つことにした（§9） |
| 0.57 | 2026年11月12日 | 月間実行回数と同時実行数の上限を決めた（§9.2）。計上先に入るRunをすべて1回と数え、同時実行数は確認待ち以外の終わっていないRunを数える。設定は管理画面の「予算」（既定と部門ごとの上書き。初期値は無制限）で、受付で断る |
| 0.58 | 2026年11月12日 | タスク単位の受付頻度（1時間あたりの実行回数）と同時実行数の上限を決めた（§9.3）。本番の実行だけを数え、修正チャットの実行は数えない。設定はタスクの設定（版の外。初期値は無制限）で、受付で断る。入口からの起動は429で断る |
| 0.59 | 2026年11月13日 | Runごとの金額の上限を決めた（§9.4）。そのRunのLLM呼出しの金額（サブエージェント・圧縮・評価の判定を含む）に、基盤の既定の上限を1つ持つ（管理画面の「予算」。初期値は無制限。タスクごとの上書きは持たない）。強制は月間予算と同じ形（呼出しの前の予約、まとめの1ステップ、残り2割の知らせ）で、終わり方 `cost_limit` を足した。「料金とほかの上限」は§9.5にした |
| 0.60 | 2026年11月14日 | ワークスペースの保存期限での自動の削除を決めた（§8）。期限は会話の最後のRunが終わった時から数え（最終更新からではない）、終わっていないRunがある会話は消さない。設定は基盤の設定（管理画面の「基盤の設定」。初期値30日、空なら自動では消さない）で、1日1回の `cleanup_workspaces`（管理コマンドでも動かせる）が消す。消せずに残ったsnapshotも同じ処理で消し直す |
| 0.61 | 2026年11月14日 | 実行の残骸の定期の回収を決めた（§8）。Workerのホストごとにあるもの（終わったAttemptのSandboxのコンテナ・作業領域）は、Q2のScheduleがクラスタの1台でしか動かないので、管理コマンド `cleanup_worker` を各ホストのcronから1時間ごとに流す。確定する前に落ちたsnapshot・サブエージェントへのコピーの実体（記録のないobject）は、1時間ごとのSchedule `cleanup_objects`（管理コマンドでも動かせる）が消す。leaseが切れてから1時間は消さない。記録のないobjectを探すため、Storage Backendの契約に list_keys を足した（§7.8） |
| 0.62 | 2026年11月15日 | Pythonのpackageの追加を決めた（§7.6・§7.7）。カタログ（PythonPackage）は基盤管理者が登録し、直接頼めるのは登録したものだけで、推移依存は登録したpackageの依存として許す。取得はRuntime Profileのイメージの短命の取得用コンテナ（mount・Secretなし、外へ出られる）で行い、wheelを内容のhashで保存先に置く。追加は会話のEnvironment Revisionとして引き継ぎ、Sandboxを起動するたびに入れ直す（`/packages` のmountはやめ、`/tmp` へ写して入れる）。イメージのpackageより新しい版は追加の環境で上書きしてよい。版・platformが変わったら同じ版で取り直す。サブエージェントの追加は子の環境だけ |
| 0.63 | 2026年11月16日 | Plugin Registryの初期の実装を決めた（§3.11.1〜§3.11.4）。自社のPluginはentry points（`yoriki.plugins`）で、本体のPluginはコードで同じ型の宣言を作り、読み込む時に形を確かめ、migrateの後にDBへ登録する。有効・停止はDBに持って基盤管理者が管理画面で切り替える（自社のPluginは派生のimageで足す）。有効・停止の単位はPlugin、Connector・出口・入口はextension_idでAdapterを指す。停止はそれを使うものを停止したのと同じ扱い。契約の版の番号は持たず、インターフェースは形（基底クラス・抽象メソッド・引数）だけを確かめ、破壊的な変更は型に表れる形で行う。例外は契約の3つの型と予期しない失敗に分ける。合致度は適合テストの道具（capabilityごと）と実行時の観察で追う。deprecatedなものは新しく選べなくする。画面からの追加とマーケットプレイスは後で |
| 0.64 | 2026年11月17日 | 対話の連携（Channel Plugin）の初期の実装を決めた（§3.11・§4.6・§4.7）。拡張種別 `channel` を足し、最初はSlackだけにする（Teams・Discordは続けて同じ契約に足す）。Slackのアプリ1つを連携の接続（ChannelConnection。連携の管理者が作り、Bot token・Signing secretを暗号化して持つ）とし、チャネルは出口の1つの種類として範囲つきで登録する。タスクの版に対話の出口を足し（InteractionBindingは別のModelにしない）、それがあるRunは答える人がいるRunとして扱う。スレッドはRunごとに最初の質問のときに作る。質問は選択肢のボタンつきで投稿し、ボタンと普通の返信の両方で回答を受け、確認ごとに1回だけ確定する（回答者はSlackのユーザーで記録し、権限は増えない）。受信はHTTP（Events APIとInteractivity）だけで、記録してすぐに200を返し、適用はqclusterで行う。完了・失敗・停止は、状態、最後の応答、Runの画面へのリンクを報告する。タスクのRunの画面からも、作業の記録を見られる人と起動した本人が回答でき、Slackとの競合は1回だけ確定する。チャネルからの起動、スレッドからの停止、起動した本人の追加指示、DM、Socket Modeは後で |
| 0.65 | 2026年11月20日 | DiscordのChannel Pluginを決めた（§3.11・§4.6・§10）。接続はBot＋サーバー（guild）1つ。親メッセージから公開スレッドを作る。ボタンはHTTPの受け口（Interactions Endpoint URL。Ed25519）で受け、スレッドへの返信は常駐するchannel-listener（`run_channel_listener`）がGatewayで受ける。listenerは接続ごとのDBのリースで担当を1台にし、新しいセッションでつないだときは確認待ちのスレッドを読み直す。Channelの契約に、常時接続で受ける任意の能力を足した |
| 0.66 | 2026年11月20日 | タスクのRunの画面に対話のスレッドを出すことを決めた（§4.7）。出口・チャネルの名前、スレッドの状態とリンクを、Webから回答できる人に見せる。リンクはスレッドを作ったときにAdapterから得て保存する |
| 0.67 | 2026年11月20日 | 対話の出口の登録・編集で、チャネルを一覧から選べるようにした（§4.6）。Channel Pluginの任意の能力 `list_channels` を足し、Slackは公開チャネル（botが参加しているかを示す）、Discordは投稿できるテキストチャネルを返す。IDの入力も残し、保存のときの確かめは変えない |
| 0.68 | 2026年11月20日 | 対話の受信の記録の保持を決めた（§8）。Runに結び付かなかった受信（照合できない・取り込まない）は、処理した時点で本文・表示名・ボタンの値を消し、受けてから30日で行を消す（1日1回のSchedule `cleanup_channel_receipts`。管理コマンドも同じ名前）。Runのスレッドの受信は、取り込まないものもRunに結び付け、Runに結び付いた受信とスレッドの対応は自動では消さない |
| 0.69 | 2026年11月20日 | スレッドからの停止を決めた（§4.6・§4.7）。親メッセージに、Runが動いている間だけ「停止」のボタンを置き、チャネルの参加者が押せる（Slackは確認のダイアログ、Discordは押した本人だけへの確認のメッセージと「停止する」のボタン）。照合の後にWebと同じ共通の経路で停止を依頼し、止めた人はチャットツールのuser IDと表示名で記録してスレッドに知らせる。報告を投稿したらボタンを消す。スレッドを作る前はWebからだけ止める |
| 0.70 | 2026年11月24日 | Workerのdrainを決めた（§5.3・§7.9・§10、deployment.md §6）。全Workerに1つの印で新しいAttemptを止め、受付は続ける。動いているRunは区切りで保存して順番待ちに戻り、ジョブとサブエージェントは終わるのを待つ。親が順番待ちの間もサブエージェントは動き続け、その間の停止は停止中を経ることを明記した |
| 0.71 | 2026年11月24日 | LLMの接続の同時実行数と1分あたりの要求数の上限を守る方法を決めた（§4.8）。接続ごとに全Workerを通して数え、空かなければ10分まで待ち、その後はプロバイダの障害として扱う |
| 0.72 | 2026年11月24日 | モデルの応答の途中での停止を決めた（§5.3、harness.md §10.8・§11.2）。停止の依頼があれば、モデルが黙っている間でも1〜2秒で応答を打ち切る。途中までの文は会話に残して次のRunの文脈にも入れ、利用量は見積もりで記録する（§9.1） |
| 0.73 | 2026年11月28日 | タスクの実行の論理削除を決めた（§8、authorization.md §7.1）。その実行のログを見られる人が消し、消した実行は誰にも見せない。まだ送っていない配信と取得URLは使えなくし、状態を確かめる口は404を返す |
| 0.74 | 2026年11月28日 | agentセッションの物理削除を決めた（§8、authorization.md §10）。運用者が管理コマンドで、論理削除から指定した日数を過ぎたものを消す。利用量の記録と入口の受付は行を残して参照を空にし、ファイルの実体はほかから参照されていないものだけを、削除の予約をしてから消す |
| 0.75 | 2026年11月30日 | 監査ログの画面を決めた（§8、authorization.md §7.3・§10）。`auditlog.view_logentry` を持つ人が管理画面で全件を見て、対象の種類・操作した人・期間で絞る。見るだけで、変わった列を前と後で出す |
| 0.76 | 2026年11月30日 | 監査ログの画面に足した（§8）。絞り込みに対象のIDと操作の種類を足し、絞り込んだ結果をCSVで書き出せるようにした（10万件まで）。変わった列の外部キーは今の表示名とIDで、真偽の値は「はい」「いいえ」で出す |
| 0.77 | 2026年12月5日 | 会話のタイトルを決めた（§11.2）。最初の発言から付け、持ち主が見出しのメニューから変えられる。空には戻さない |
| 0.78 | 2026年12月6日 | 個人のConnectorを決めた（§4.9.7）。対象はGoogle DriveとMicrosoft（OneDrive・SharePoint）の読取り。tokenはログインでは取らず、使う人だけが業務画面で接続して同意する（§10.0を改めた）。OAuthのアプリはSSOとは別の連携先として登録し、接続できるのは自社のアカウントだけ。個人のConnectorはサービスごとに1人1つで、本人が見られるもの全部を扱う |
| 0.79 | 2026年12月6日 | 個人のConnectorの操作を決めた（§4.9.7、harness.md §10.2）。ファイルのTool（検索・一覧・取得）は社内DBのToolと同じくいつも出し、検索の条件はYorikiが組み立てる。取得は1つのファイルで100MBまで。サービスごとの処理はPluginにせず本体のコードに置く。個人のタスクで使うのは後の段階 |
| 0.80 | 2026年12月6日 | 個人のConnectorのMicrosoft（OneDrive・SharePoint）の操作を決めた（§4.9.7、harness.md §10.2）。検索はMicrosoft Search APIで、OneDriveとSharePointをまとめて探す。一覧の起点は本人のOneDriveの直下とフォローしているサイト。Officeの文書はそのまま取る |
| 0.81 | 2026年12月7日 | 個人のConnectorを使える場所を決めた（§4.9.7、authorization.md §5.1・§6、harness.md §10.2）。本人の個人のタスク（定義で選べる。手動実行・チャットからの起動・修正チャット）で使う。スケジュールの入口で使うのは本人が無人の実行を有効にしたときだけで、その設定は入口と一緒に足す。定義で選んだもののtokenが使えなければ受付で断る。Skillで宣言できるのは個人のSkillだけ。Draftの評価とSkillのスクリプトからは使わない |
| 0.82 | 2026年12月7日 | スケジュールの入口を決めた（§4.2、authorization.md §6）。時刻はよく使う形かcron式で、基盤のタイムゾーンで解釈する。1分ごとのSchedule 1つが予定を過ぎた入口のRunを作り、止まっていた間の分は最新の1回だけ動かす。入力の値は入口に固定する。始められなかったときは受付の記録に理由を残し、本人（個人のタスク）か入口を保存した人へ画面の通知を送る。個人Connectorを無人で使うのは、本人がスケジュールの入口ごとに有効にしたときだけ |
| 0.83 | 2026年12月10日 | スケジュールの入口の受付の記録の保持を決めた（§4.2・§8）。Runを持たないもの（始められなかった・停止中で動かさなかった・Runを物理削除した）は、受けてから30日で消す（1日1回のSchedule `cleanup_trigger_receipts`。管理コマンドも同じ名前）。入口ごとの最新の1件は残す |
| 0.84 | 2026年12月11日 | Swagger UIを開発時（DEBUG）だけにした（§10.0）。本体を外部から読み、インラインのスクリプトを使うので、画面・Djangoの応答に付けるCSP（deployment.md §4.1）と両立しないため。スキーマはすべての環境で提供する |
| 0.85 | 2026年12月13日 | 参照のなくなったファイルの回収を決めた（§8）。`cleanup_objects` で、DBに記録する前に落ちた実体（ファイルのkeyにDBの識別子と日付を入れ、2日より前のものだけ）、Localの書き込み途中の一時ファイル（1日）、送らなかった添付（7日）、どこからも参照されない資料の版（1日）、どの環境の版からも参照されないwheel（最後に使ってから1日）を消す。環境の版は自動では消さない |
| 0.86 | 2026年12月14日 | 記録の保持期限を決めた（§3.7.1・§8）。画面の通知は作ってから90日で消す（`cleanup_notifications`）。Draftの評価のRunの会話は、評価が終わってから90日で物理削除する（`cleanup_evaluation_sessions`。結果の行は残す）。配信・配信の試行・ファイルの取得用URL・取得の記録とタスクのRunの会話は、履歴と同じく自動では消さない |
| 0.87 | 2026年12月17日 | 上限に達したことの通知（§9.6）と利用量の内訳（§9.7）を決めた。月の予算の8割・月の予算・月の実行回数・同時実行数・Runごとの金額の上限に達したときに、計上先・月・種類ごとに1回、業務画面でその計上先を見られる人と予算の管理者へ画面の通知で知らせる（受付で断ったときではなく、達したとき）。業務画面の「利用量」で月を選べるようにし、計上先の人ごと・タスクごと（会話の題名・個人のタスクの名前は出さない）と、自分の利用の会話ごと・タスクごとの内訳を出す。管理画面の予算にも計上先ごとの内訳を出す |
| 0.88 | 2026年12月17日 | Runの利用額の表示（§9.4）と利用量の内訳のCSV（§9.7）を決めた。Runの利用額を、Runごとの上限と並べて、会話とタスクのRunの作業の欄・タスクのRunの画面の概要・実行の履歴・Draftの評価の結果に出す（結果だけを見る人には出さない）。内訳は、業務画面では計上先ごとと自分の利用、管理画面では計上先ごとと全部門とシステムの枠をまとめて、1行を内訳の1行にしたCSVで書き出せる |
| 0.89 | 2026年12月17日 | タスク単位の上限の既定と0（§9.3）、Runごとの金額の上限の部門・タスクの上書き（§9.4）、タスク単位の上限に達したことの通知（§9.3・§9.6）を決めた。タスクの1時間あたりの実行回数・同時実行数の上限は、空なら管理画面の「予算」で決める基盤の既定に従い、0なら本番の実行を受け付けない。Runごとの金額の上限は部門ごとに上書きでき、タスクでは計上先の上限より下げるだけの値を決められる。タスク単位の上限に達したら、タスクを管理できる人に、タスク・種類ごとに1日1回、画面の通知で知らせる |
| 0.90 | 2026年12月18日 | 利用量の確定しない要求の扱い（§9.5）を決めた。送った後に失敗した呼出しを見積もりで記録し、プロバイダの請求との照合（Reconciler）は持たない |
| 0.91 | 2026年12月19日 | タスクの実行の空き待ち（§9.8）を決めた。タスクの本番の実行は、計上先・タスクの同時実行数の上限に達していても断らず、空き待ちにして受け付け、計上先ごとに受け付けた順に空いたら始める。待てるのはタスクごとに100件、24時間まで。会話の発言・修正チャット・Draftの評価と、月の予算・実行回数・受付頻度は今までどおり断る |
| 0.92 | 2026年12月21日 | Webhookの入口の後回しを決めた（§4.2）。署名での認証（本文のHMAC-SHA256とStandard Webhooks。入口ごとに鍵か署名を選ぶ。秘密は貼るか生成し、暗号化して保存する）、重複のキーの期限（受けてから30日で判定に使わない）、入口ごとの1時間あたりの受付回数の上限（空は無制限。超えたら429）、1つのタスクの中で入口の名前を重ねないこと |
| 0.93 | 2026年12月21日 | Workerの一覧と1台だけのdrainを決めた（§10、deployment.md §6）。各qclusterが30秒ごとに名前（hostname）と最後に確かめた時刻を記録し、2分記録がなければ止まったと見なし、1日記録がなければ清掃で消す。drainは全体の印に加えて、一覧から選んだ1台にも付けられ、その台の印は同じコンテナの再起動では残る。管理画面の「Worker」で一覧とdrain・解除を扱う。全体のdrain中は順番待ちのRunにそのことを添える |
| 0.94 | 2026年12月25日 | 本番の実行の再実行（§11.9）を決めた。終わった実行の画面から、元の入力を確かめて直し、タスクの今の版と今の権限で新しい手動実行を始める。ファイルと入口の本文、スケジュールの予定時刻、機密の区分を引き継ぎ、結果は今の版の通知先へもう一度送る |
| 0.95 | 2026年12月27日 | タスクの版の中身と差分、以前の版に戻す操作、実行の状態の自動反映（§11.9）を決めた。版を開くと1つ前の版からの変更と中身を見られ、以前の版は、今の版から変わるところを確かめて編集欄に読み込み、いつもの保存で新しい版にする。実行の履歴と `/runs` は、表示している間だけ15秒ごとに読み直す |
