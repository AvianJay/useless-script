# ✅ ServerWebVerify — Web 認証 管理員

新しいメンバーにはまず「未認証」ロールを付け、ボタンを押して Discord でログインし、CAPTCHA を通過してから入場してもらいます。Bot アカウントもサブ垢 10 個持ちの人も、まとめて入口で待機です (｀・ω・´)

| コマンド | 説明 |
| --- | --- |
| `/webverify quick_setup` | 対話式セットアップウィザード（おすすめ）：CAPTCHA、未認証ロール（ワンクリック作成も可）、自動付与の条件、通知、地域アラート、関連ブラックリストを順番に設定し、最後に認証ボタンをチャンネルへ投稿できます |
| `/webverify setup` | 既定値で設定を作成して有効化（Turnstile、最小アカウント年齢 7 日、DM 通知）。**既存の設定を上書きします** |
| `/webverify enable` / `/webverify disable` | Web 認証のオン／オフ |
| `/webverify status` | 状態、CAPTCHA、未認証ロール、地域アラートと関連ブラックリストの設定が揃っているかを表示（自分にだけ表示） |
| `/webverify set_captcha <captcha_provider>` | CAPTCHA を選択：なし、Cloudflare Turnstile（既定）、Google reCAPTCHA |
| `/webverify set_unverified_role <role>` | 未認証ロールを指定 |
| `/webverify create_unverified_role [name]` | 未認証ロールを作成（既定名「未確認のメンバー」）し、全テキストチャンネルでメッセージ送信とスレッド作成を禁止 |
| `/webverify autorole <enable> <trigger>` | 新規メンバーに未認証ロールを自動で付ける条件を設定。下の「自動付与の条件」を参照 |
| `/webverify minage <min_age>` | 「アカウントが新しすぎる」条件の日数（既定 7） |
| `/webverify verify_notify [type] [channel] [title] [message]` | 認証の案内をどう送るかを設定。下の「認証の案内」を参照 |
| `/webverify force-verify <user>` | メンバーを未認証に戻し、もう一度認証させます |
| `/webverify start-force-verify <duration>` | 指定した期間（例：`1h`、`30m`）は、条件に関係なく新規メンバー全員に認証を求めます |
| `/webverify country-alert <enable> <mode> <countries> <channel>` | 地域アラートを設定 |
| `/webverify manual-check-country [user]` | 指定した人（または認証済みメンバー全員）の認証地域を確認 |
| `/webverify check_relation <user>` | 関連アカウントを確認 |
| `/webverify relation_action <user> <action>` | 指定した人と、このサーバーにいるその関連アカウント全員にアクション文字列を実行。結果は公開表示 |
| `/webverify relation-blacklist add <relation_id>` | 関連 ID をこのサーバーのブラックリストに追加 |
| `/webverify relation-blacklist remove <relation_id>` | ブラックリストから削除し、その処置履歴も消去 |
| `/webverify relation-blacklist list` | ブラックリストの設定と、各関連 ID に属するアカウント数を表示 |
| `/webverify relation-blacklist configure <action> <channel>` | 処置とレポートチャンネルを設定し、自動処置を有効化 |
| `/webverify relation-blacklist disable` | 自動処置を無効化 |
| `/webverify relation-blacklist scan` | 現在のメンバーのうち処置対象になる人をプレビューし、確認してから実行 |
| 右クリック →「アプリ」→「ユーザー認証を強制する」 | `/webverify force-verify` と同じ |
| 右クリック →「アプリ」→「ユーザーを手動で認証する」 | メンバーの未認証ロールを直接外し、本人に DM で知らせます |

> **ヒント：**`/webverify` は既定で「サーバー管理」権限、2 つの右クリックメニューは「管理者」権限が必要で、どれもサーバー内でのみ使えます。メンバーに処置したり個人情報を表示したりする `check_relation`、`relation_action`、`manual-check-country`、`force-verify`、`start-force-verify`、`relation-blacklist scan` は常に「管理者」権限が必要で、「サーバー管理」だけでは使えません。[サーバーパネル](/panel/)や `/gettingstarted` からも設定できます。

## 認証の流れ（メンバー目線）

1. 未認証ロールが付いたら、DM か認証チャンネルにある「確認に行く」ボタンを押します。
2. Discord でログインして許可します。要求するのは `identify`（アカウントの基本情報）だけなので、パスワードや DM は見えません。
3. 認証ページで CAPTCHA を通過します（サーバーが使っている場合）。ログイン後の認証ページは 10 分以内に完了してください。時間切れならボタンを押し直せば OK です。
4. 通過すると未認証ロールを外し、DM で成功をお知らせします。

## 自動付与の条件

`/webverify autorole` は、新規メンバーにいつ未認証ロールを自動で付けるかを決めます（Bot は対象外）。先に未認証ロールを設定しておいてください。

| 条件 `trigger` | 付与するタイミング |
| --- | --- |
| 常に付与 `always` | 新規メンバー全員に認証を求める |
| アカウントが新しすぎる `age_check` | アカウント年齢が `minage` 日（既定 7）未満 |
| 認証履歴なし `no_history` | 私を使っているどのサーバーでも Web 認証を通過したことがない |
| 過去にフラグあり `has_flagged_history` | Bot オーナーが管理するフラグデータに載っている |
| 以前サーバーを抜けた `left_guild_before` | 以前このサーバーを抜けたことを私が記録している |

`always` 以外の条件は重ねられます。同じ条件をもう一度選ぶと解除され、どれか 1 つでも当てはまれば付与します。`always` を選ぶと条件が「常に付与」にリセットされます。

## 強制認証

- `/webverify force-verify` または右クリックの「ユーザー認証を強制する」：そのメンバーに未認証ロールを付けます。
- `/webverify start-force-verify <duration>`：その期間内に参加した新規メンバーは全員認証が必要になります。`autorole` が有効なときだけ機能します。
- アクション文字列の `force_verify [期間]`（「モデレーションツール」「自動モデレーション」、AntiBeast などで使用可）：対象に同じことを行い、期間を付けると `start-force-verify` の期間も同時に開始します。

## 認証の案内

`/webverify verify_notify` の `type`：

- `channel`（コマンドの既定）：`channel`（既定は今いるチャンネル）に「確認に行く」ボタン付きの認証メッセージをすぐ投稿します。
- `dm`：以後、未認証ロールが付いた人（自動付与、強制認証、管理者が手動で付けた場合も含む）に認証ボタンを DM します。
- `both`：両方行います。

`title` と `message` は自由に変更でき、既定は「サーバーのWeb認証」と「Web 認証を完了するには、下のボタンをクリックしてください。」です。

## 地域アラート

メンバーが認証に成功すると、IP からおおよその位置を調べ、条件に当てはまればアラートチャンネルに通知します（ユーザー、ID、地域、都市、国コード）。通知だけで、自動処置はしません。

- `mode`：ブロックリストモード（国がリストにあれば通知）か、許可リストモード（国がリストになければ通知）。
- `countries`：ISO の 2 文字の国・地域コードをカンマ区切りで（例：`US,CN,RU`）。
- アラートチャンネルでは、私に閲覧・メッセージ送信・埋め込みリンクの権限が必要です。

`/webverify manual-check-country` は地域アラートが有効なときに使えます。`user` を指定すると、その人の直近の認証位置と「アラートが出るかどうか」を表示し、指定しなければ、このサーバーの認証済みメンバーのうちアラート条件に当てはまる人を一覧にします。

## 関連アカウントと関連ブラックリスト

認証のたびに IP とブラウザーのフィンガープリントを記録し、同じ IP か同じフィンガープリントを使ったアカウントを同じ「関連 ID」（UUID）にまとめます。この関連データは私の Web 認証を使っている全サーバーで共有されるので、関連アカウントにはあなたのサーバーにいない人が含まれることもあります。

- `/webverify check_relation`：その人の関連 ID と関連アカウントを一覧表示（自分にだけ表示）。
- `/webverify relation_action`：その人と、このサーバーにいる関連アカウントにまとめてアクション文字列を実行します。あなたか私よりロールが下でない人はスキップされます。
- **関連ブラックリスト**：`add` で関連 ID を追加し、`configure` で処置とレポートチャンネルを設定します。以後、ブラックリストの関連に属する誰かが認証を通過すると、その関連のうちこのサーバーにいる全アカウントに処置を実行し、結果をレポートチャンネルに投稿します。使えるのは `ban`、`kick`、`mute`（`timeout`／`to`）、`force_verify`、`send_mod_message`（`smm`）のみです。
- 同じアカウントには同じアクション文字列で 1 回だけ処置します。アクション文字列を変えると、全員が再び対象になります。すでにサーバーにいる人を処理したいときは、`scan` でプレビューしてから確認してください。

## プライバシー：認証時に記録されるもの

- あなたの Discord アカウント ID（Discord ログインから取得）
- IP アドレス、ブラウザーのフィンガープリント（ハッシュ値）、認証日時
- IP から調べたおおよその位置（国、地域、都市）。第三者の IP 位置情報サービスで照会し、キャッシュします
- CAPTCHA の判定は、サーバーが選んだ Cloudflare または Google が行います

これらのデータは、関連アカウントの判定、地域アラート、「認証履歴なし」条件に使われます。

## 必要な権限

未認証ロールの付け外しに「ロールの管理」が必要で、私のロールが未認証ロールより上である必要があります。`create_unverified_role` はチャンネル権限を設定するため「チャンネルの管理」も必要です。対象は既存のテキストチャンネルだけなので、ボイスチャンネルやあとから作ったチャンネルの権限は手動で設定してください。
