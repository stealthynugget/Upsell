# Upsell schema notes (read from Databricks on 2026-12-10)

Workspace: `https://623546132844934.4.gcp.databricks.com` (GCP), profile `Nishanth Kumar S`.
Catalog and schema: `databricks_to_bigquery_623546132844934.airband_upsell_synth`.
SQL warehouse: `Serverless Starter Warehouse` (id `b4a076f08e6ddb6a`, currently stopped, auto-starts).

## Row counts (vs the brief's 30,000 customers)

| Table | Rows |
|---|---|
| customer_dim (= silver_customer, ground_truth, marketing_consent, silver_consent) | 48,584 |
| usage_monthly (= silver_usage_monthly) | 672,516 |
| care_cases (= silver_care_cases) | 42,195 |
| campaign_history (= silver_campaigns, gold_campaign_training) | 57,520 |
| gold_next_best_offer (= gold_offer_scores, gold_segments) | 39,695 |
| gold_campaign_results | 24 |
| gold_model_metrics | 8 |
| gold_segment_summary | 9 |
| gold_targeting_evaluation | 20 |
| offer_catalogue (= silver_offers) | 3 |

Not in the schema: `monthly_cycle`, `nov_upsell`, `nov_funnel`. These are hard-coded VALUES inside the dashboard.

## Offers (real codes differ from the overview)

| offer_id | from_tech | name | uplift MRR £ | margin | one-off cost £ |
|---|---|---|---|---|---|
| FTTP_SPEED_UP | FTTP | FTTP speed-tier upgrade | 8.0 | 0.70 | 0 |
| FWA_DATA_UP | FWA | FWA data/speed plan upgrade | 6.0 | 0.60 | 0 |
| FWA_TO_FTTP | FWA | FWA to FTTP migration | 10.0 | 0.55 | 150 |

## Decision mix (gold_next_best_offer)

| action | customers |
|---|---|
| send offer | 29,266 |
| suppress: no consent | 7,457 |
| no action: not worth contacting | 2,273 |
| suppress: recent complaints | 699 |

## Campaign history by month (campaign_history)

| month | treated | holdout | converted (30d) | opted out |
|---|---|---|---|---|
| 2025-11 | 4,488 | 453 | 272 | 73 |
| 2025-12 | 3,474 | 370 | 199 | 50 |
| 2026-01 | 4,005 | 416 | 245 | 58 |
| 2026-02 | 3,918 | 437 | 252 | 70 |
| 2026-03 | 3,215 | 341 | 171 | 47 |
| 2026-04 | 3,730 | 436 | 227 | 73 |
| 2026-05 | 4,853 | 552 | 302 | 87 |
| 2026-06 | 4,684 | 517 | 303 | 70 |
| 2026-07 | 4,942 | 557 | 306 | 82 |
| 2026-08 | 4,915 | 506 | 324 | 86 |
| 2026-09 | 4,852 | 556 | 325 | 99 |
| 2026-10 | 4,785 | 518 | 285 | 67 |

No November 2026 rows in campaign_history. The November page uses the hard-coded sales inputs.

## Model metrics: a caution for the partnership story

- Uplift models (qini_auc): T-learner test 0.0029, S-learner validation 0.0023, transformed outcome validation 0.0020. Random baseline is 0.0. The current rule (time at ceiling) is -0.0022.
- Propensity model: roc_auc_treated 0.62 (weak), qini_auc -0.0008.

The uplift models only just beat random. Do not present them as proven lift without saying so.

## Columns (key tables)

- **customer_dim**: customer_key, order_id, location_id, tech, start_date, end_date, speed_down_mbps, data_allowance_gb, price_per_month, site_key, signal_quality, fttp_available, tenure_months_at_end, package_name, upgraded_c, mid_contract_upgrade_c, package_upgrade_order_c, net_arpu_increase_c, churn_c, at_risk_customer_c, contract_status_c, lifecycle_status_c, cancellation_reason_c, loc_coverage_lifecycle_c, loc_grade_c, loc_gigabit_ready_c, loc_area_c, loc_short_post_code_c, latitude, longitude
- **usage_monthly**: customer_key, order_id, month, tech, package_down_mbps, data_gb, peak_hour_mbps_avg, pct_time_at_speed_ceiling, connected_devices, site_congestion, pct_allowance_used, overage_gb
- **campaign_history**: campaign_id, wave_id, send_date, customer_key, order_id, offer_id, channel, treatment_flag, holdout_flag, delivered, opened, clicked, converted_30d, conversion_date, new_mrr_uplift, opted_out
- **gold_next_best_offer**: customer_key, tech, best_offer, propensity, uplift, expected_value_gbp, action, cluster_name
- **gold_offer_scores**: customer_key, tech, offer_id, propensity, uplift, expected_value_gbp, rank_in_customer
- **gold_campaign_results**: wave_id, send_month, offer_id, tech, n_treated, n_holdout, conv_treated, conv_holdout, mrr_treated, optout_treated, optout_holdout, rate_treated, rate_holdout, lift_pp, lift_se, incremental_conversions, avg_mrr_per_conversion, incremental_mrr, optout_rate_treated, optout_rate_holdout
- **care_cases**: case_id, customer_key, created_date, category, priority, resolution_days, csat
- **marketing_consent**: customer_key, email_opt_in, sms_opt_in, phone_opt_in, post_opt_in, do_not_contact, legal_basis, opt_out_date, opt_out_channel
- **gold_model_metrics**: model, split, metric, value, chosen_uplift_learner

## Implications for synthetic data

1. Real base is 48,584 customers. Either match the real numbers, or use 30,000 as the brief asked. Ask the lead which.
2. Use the real offer codes and uplift values above.
3. Campaign volumes are about 3,200–4,900 treated customers per month, with a holdout of about 9–10%. Conversion is about 5–9%.
4. The generator's column names are placeholders. Align them with the schemas above.
