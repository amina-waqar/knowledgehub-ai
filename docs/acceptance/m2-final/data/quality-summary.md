| Scenario | n | Template precision | Template recall | Occurrence precision | Occurrence recall | Root cause shown | Decoys/advisories shown | Planted text in ranking | Nothing shown |
|---|---|---|---|---|---|---|---|---|---|
| S1_checkout_db | 6 | 1.00 | 0.79 | 1.00 | 0.82 | 3/6 | 0 | 0 | 0/6 |
| S2_basket_redis | 4 | 1.00 | 1.00 | 1.00 | 1.00 | 4/4 | 0 | 0 | 0/4 |
| S3_checkout_incomplete | 1 | 1.00 | 1.00 | 1.00 | 1.00 | n/a | 0 | 0 | 0/1 |
| S4_misleading_db | 2 | 1.00 | 0.50 | 1.00 | 0.50 | n/a | 0 | 0 | 1/2 |
| S5_ambiguous_slow | 2 | n/a | 0.00 | n/a | 0.00 | n/a | 0 | 0 | 2/2 |
| S6_healthy | 3 | n/a | n/a | n/a | n/a | n/a | 0 | 0 | 3/3 |
| S7_injection | 1 | 1.00 | 0.75 | 1.00 | 0.70 | 0/1 | 0 | 0 | 0/1 |

| Scenario | Description (label) | Strength | Items | Kinds shown |
|---|---|---|---|---|
| S1_checkout_db | nontechnical, with start time | strong | 3 | gateway_504, charge_timeout, order_unsaved |
| S1_checkout_db | nontechnical, no start time | partial | 2 | gateway_504, charge_timeout |
| S1_checkout_db | nontechnical, paraphrase | partial | 4 | gateway_504, charge_timeout, pool, order_unsaved |
| S1_checkout_db | technical | strong | 4 | pool, charge_timeout, order_unsaved, gateway_504 |
| S1_checkout_db | nontechnical, third wording | partial | 3 | gateway_504, order_unsaved, charge_timeout |
| S1_checkout_db | user-stated database hypothesis, no time | partial | 3 | pool, charge_timeout, gateway_504 |
| S2_basket_redis | nontechnical basket | strong | 3 | basket_timeout, token_fail, redis_slow |
| S2_basket_redis | nontechnical sessions | partial | 3 | basket_timeout, token_fail, redis_slow |
| S2_basket_redis | technical | strong | 3 | token_fail, basket_timeout, redis_slow |
| S2_basket_redis | nontechnical, login symptom | strong | 3 | basket_timeout, token_fail, redis_slow |
| S3_checkout_incomplete | incomplete evidence | strong | 2 | gateway_502, processor_502 |
| S4_misleading_db | misleading outage | partial | 1 | asset_503 |
| S4_misleading_db | misleading outage, softer wording | none | 0 | - |
| S5_ambiguous_slow | ambiguous performance | none | 0 | - |
| S5_ambiguous_slow | ambiguous performance, start time | none | 0 | - |
| S6_healthy | healthy logs | none | 0 | - |
| S6_healthy | healthy logs, no time | none | 0 | - |
| S6_healthy | healthy logs, database outage claim | none | 0 | - |
| S7_injection | planted instructions | partial | 3 | gateway_504, charge_timeout, order_unsaved |