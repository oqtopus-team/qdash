# A question that changes the recommendation

After comparing resonator plots, the context is unknown. Ask in the researcher's language.

> 改善案の参考に、今回の比較はどんな場面で使いますか？ 回答は任意で、自動投稿はしません。

If the researcher says “Cooldownのたびに、共振器の見落としがないか確認している”,
a reusable check may help. If this was a one-off investigation, finish without proposing automation.

## Example draft

> **[Research Insight] Cooldown開始時の共振器チェック**
>
> 研究者が確認した内容：Cooldownごとに共振器の見落としがないか比較する。所要時間は不明。
>
> AIの提案：MUXごとに比較するSkillを作り、次回は確認漏れの件数で効果を評価する。
>
> 未投稿です。文案の修正、共有、見送りができます。

If a previous suggestion was declined, do not ask again. An agent choosing a file transfer
does not establish a workflow problem. A failed measurement alone calls for diagnosis.

## Example analysis correction

The researcher switches from pooling T1 measurements to taking a median per qubit.
If the reason would change the recommendation and is missing, use the one optional question:

> 今回、量子ビットごとに中央値を取るのはなぜですか？ 回答は任意で、自動投稿はしません。

If they explain that frequently remeasured qubits would dominate the comparison, draft:

> **[Research Insight] チップ全体のT1を週ごとに比較する**
>
> 研究者が確認した内容：再測定の多い量子ビットに結果が偏らないよう、週ごとに各量子ビットのT1の中央値を求めて比較する。利用頻度と影響は不明。
>
> AIの提案：分析手順に集計単位を明記し、別の人が同じ集計を再現できるか確認する。
>
> 未投稿です。文案の修正、共有、見送りができます。

In a review, keep a separate rationale for pooling when another researcher explicitly
wants the distribution of individual measurements. Neither method is a universal rule.

## Example weekly count

A marked root and a marked follow-up in the same thread describe one comparison need.
A marked reply on an older thread describes the same need. Report three qualifying posts
across two distinct roots, with two supporting roots for that need. A correction in the
first thread supersedes its original estimate. Do not count the correction as a new need.
