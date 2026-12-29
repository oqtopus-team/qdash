# Conversation examples

Adapt the wording to the researcher's language and keep the offer separate from the scientific answer.

## Comparing plots takes extra steps

Researcher: “MUXごとに毎回グラフを開き直すのが手間なんだよね。”

After delivering the comparison, offer this draft (`inefficient_workflow`):

> 「MUX間で共振器の結果を比較するとき、グラフを一つずつ開く手間を省けるよう、横並びで表示したいです。」
>
> プロジェクトのForumに共有しますか？ 文案の修正や見送りもできます。
> メンバーが閲覧でき、新規投稿はSlackに通知される場合があります。

If they reply “測定日も入れて”, revise the draft to mention showing measurement dates.
Wait for agreement to that revision. Keep actual dates and results out of the report.

## A request for an addition

Researcher: “Could QDash remember my plot layout? Please suggest that.”

Draft (`feature_request`): “I want to reopen a comparison without rebuilding the layout each time,
so please let me save it for reuse.”

## A confusing result

Researcher: “I can't tell whether ‘latest’ means the same run for every qubit.”

Resolve the question first. If an offer is appropriate, draft (`ambiguous_response`):
“When comparing the latest results, I need to see which entries came from different runs.”

## No offer

“Compare the latest plots” is a task. “The resonance disappeared again” calls for diagnosis.
Neither says that QDash made the work difficult. Continue the research task without a feedback prompt.
