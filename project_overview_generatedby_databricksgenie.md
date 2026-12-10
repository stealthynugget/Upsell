%md
# Upsell Dashboard: Project overview

## 1. Purpose
A Databricks AI/BI (Lakeview) dashboard, "upsell dashboard", for a UK fixed-broadband provider. It supports upselling existing customers on two technologies:
* FTTP: fibre to the premises.
* FWA: fixed wireless access.

The goal is to contact the right customers with the right offer, not simply more customers. It also aims to protect customer experience (consent, complaints) and campaign profitability (expected value).

Data caveats the dashboard itself states:
* Campaign results and Dec 2025 to Oct 2026 cycle data are synthetic.
* November 2026 reflects sales-team inputs. Its active/inactive split is an assumption.
* Model outputs (propensity, uplift, expected value) are estimates, not realised revenue.

## 2. Source data
Catalog and schema: `databricks_to_bigquery_623546132844934.airband_upsell_synth`.
Medallion layout (bronze, silver, gold):

| Layer | Tables referenced |
| --- | --- |
| Silver | `silver_usage_monthly`, `silver_care_cases`, `silver_dq_results` |
| Gold | `gold_segments`, `gold_segment_summary`, `gold_segment_ml_profile`, `gold_offer_scores`, `gold_next_best_offer`, `gold_campaign_results`, `gold_targeting_evaluation`, `gold_model_metrics`, `gold_customer_features_monthly` |
| Dimensions and other | `customer_dim`, `offer_catalogue`, `marketing_consent` |

The data-quality page mentions rules produced by a script called `02_silver.py`. That script is not part of this dashboard.

## 3. Business logic: Next Best Offer (NBO)
Each customer gets one decision, built from these stages:
1. Customer information: technology, usage, network experience, care history.
2. Offer eligibility: status, technology fit, commercial eligibility, consent.
3. Offer evaluation: propensity, incremental uplift, expected value (GBP).
4. Offer ranking: `rank_in_customer`.
5. Customer protection: consent, recent complaints, non-positive value.
6. Final action, one of four mutually exclusive values:
   * `send offer`
   * `suppress: no consent`
   * `suppress: recent complaints`
   * `no action: not worth contacting`

Definitions:
* **Propensity**: modelled likelihood of accepting an offer. Bands are Low (<4%), Medium (4–8%) and High (≥8%). The bands are exploratory, not validated.
* **Uplift**: extra response caused by the contact, in percentage points. It can be negative.
* **Expected value**: estimated 12-month margin of a contact.
* **Recommended ≠ contacted ≠ converted.**
* Treated vs holdout: campaign waves are compared against a randomised holdout group.

## 4. Dashboard pages
| Page | Content |
| --- | --- |
| Executive summary | Headline KPIs from every page: customers assessed, recommended, expected value, suppressed, incremental conversions and MRR, actual upsells, success rate. Also an upsells-by-month trend and NBO decisions. |
| Upsell overview | Original overview page. It has KPI counters, targeting-policy lines, lift by offer, conversion by month, NBO actions, segments pie, speed-ceiling trend, care cases, a "who to target" table, a customer map, uplift by segment, and monthly campaign trends. |
| Upsell_Analytics | Segmentation, propensity, uplift and expected value, targeting performance, and a priority-customer table (positive EV). It has its own filters (tech, segment, propensity category). |
| Next Best Offer | Decision engine explanation, offer portfolio, recommendations table, customer-level explainability (profile, usage, model evidence, "why this offer", alternatives), suppression analysis, and campaign outcomes. |
| Monthly Upsell Cycle | Month-by-month cycle (Dec 2025 to Nov 2026): reach, predicted vs expected vs actual upsells, success rate, missed opportunity, outcome pivot, and a live-insights text box. It is filtered by cycle month. |
| November Upsell Cycle | Single-cycle view built from the sales team's inputs. Key figures are 150 customers, 200 calls, 100 predicted, 10 expected, 6 actual (6% against a 10% target), and 94 missed. It includes a funnel and a missed-opportunity narrative. |
| Data quality | Table of data-quality rule results and a table of model metrics. |
| Global Filters | Technology and Segment filters that apply across pages. |

## 5. Datasets
Local metric views (YAML measures and dimensions) are preferred. Widgets use `MEASURE()` on them.

| Dataset | Notes |
| --- | --- |
| `ua_scores` | Top-ranked scored offer per customer. Has propensity, uplift and EV categories. |
| `ua_segments` | Segment summary, weighted by customers. |
| `uplift_by_segment` | Built on `gold_next_best_offer`. |
| `nbo_decisions` | One row per customer, with decision, usage evidence and explanation text. |
| `nbo_offers` | Customer–offer scores joined to the offer catalogue. |
| `nbo_consent` | Consent status distribution. |
| `nbo_campaign` | Campaign results by wave, offer and month. |
| `nov_upsell`, `nov_funnel` | Hard-coded VALUES for November. |
| `monthly_cycle` | Hard-coded monthly VALUES for Dec 2025 to Nov 2026. |

The following are plain SQL datasets: `kpi_base`, `kpi_campaign`, `kpi_nbo`, `lift_by_offer`, `conversion_by_month`, `segments`, `ceiling_trend`, `care_by_category`, `who_to_target`, `targeting_policy`, `nbo_actions`, `segments_ml`, `model_metrics`, `dq_results`, `customer_locations`.

Likely unused leftovers (check before deleting):
* `customer_dim`, a metric view over `customer_dim`.
* `customerkpis`, a copy of a table in the default schema.
* `segments`.

## 6. Filters
* **Global**: technology and segment, bound to several datasets.
* **Upsell_Analytics**: technology, segment, propensity category.
* **Next Best Offer**: technology, recommended offer, action, segment, and a single-select customer key. Many NBO widgets ignore the customer filter on purpose, so only the explainability tables respond to it.
* **Monthly Upsell Cycle**: cycle month.
* The "Live insights" text box references a `f_status` filter that does not exist on that page. Check this.

## 7. Known issues and cautions
* The Executive summary and Overview pages repeat some KPIs, so the same number can be defined in more than one place.
* Several hard-coded datasets (`monthly_cycle`, `nov_*`) must be replaced when real outcome data is loaded.
* Some Overview charts use raw columns with `disaggregatedData: true`, so they are not aggregated by the metric views.
* The dashboard is not yet published. Schedules could not be listed.
* Spelling inconsistencies exist in titles, for example "FTTP and FWATreated". Some titles also lack line breaks.

## 8. Suggested next steps
1. Confirm with the previous owner where the gold tables are built and refreshed.
2. Confirm the status of the synthetic data against real data.
3. Remove unused datasets and fix the missing status filter.
4. Publish, then set a refresh schedule.