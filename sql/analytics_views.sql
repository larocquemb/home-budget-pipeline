-- Budget allocation is a derived cost split, never an OCR/source correction.
-- Proportional shares are rounded in cents with deterministic remainder order.
CREATE OR REPLACE VIEW budget.analytics_budget_items AS
WITH inputs AS (
    SELECT i.id AS expense_item_id, i.expense_pk, i.line_total,
           CASE WHEN lower(trim(COALESCE(i.tax_code,''))) IN
               ('exempt','zero-rated','zero_rated','non-taxable') THEN 0 ELSE i.line_total END AS tax_weight,
           SUM(i.line_total) OVER receipt AS item_sum,
           SUM(CASE WHEN lower(trim(COALESCE(i.tax_code,''))) IN
               ('exempt','zero-rated','zero_rated','non-taxable') THEN 0 ELSE i.line_total END) OVER receipt AS tax_weight_sum,
           COUNT(*) OVER receipt AS item_count, COUNT(i.line_total) OVER receipt AS amount_count,
           e.receipt_item_subtotal AS subtotal, e.expense_total AS total,
           e.receipt_gst + e.receipt_pst AS tax_pool,
           COALESCE(e.receipt_tip,0) + COALESCE(e.receipt_service_fee,0)
             + COALESCE(e.receipt_recycling_fee,0) + COALESCE(e.receipt_service_fee_tax,0)
             - COALESCE(e.receipt_discount_total,0) AS adjustment_pool
      FROM budget.expense_items i JOIN budget.expenses e ON e.id=i.expense_pk
     WHERE NOT (COALESCE(e.raw_payload,'{}'::jsonb) ? 'duplicate_merge')
       AND NOT (COALESCE(e.raw_payload,'{}'::jsonb) ? 'receipt_deleted')
    WINDOW receipt AS (PARTITION BY i.expense_pk)
), classified AS (
    SELECT *, CASE
        WHEN amount_count=item_count AND item_sum=total THEN 'item_amounts_match_total'
        WHEN amount_count=item_count AND item_sum=subtotal
         AND subtotal+tax_pool+adjustment_pool=total
         AND (tax_weight_sum<>0 OR tax_pool=0)
         AND (item_sum<>0 OR adjustment_pool=0) THEN 'proportional_receipt_tax'
        ELSE 'unresolved_receipt' END AS allocation_basis
      FROM inputs
), shares AS (
    SELECT c.*, p.kind,
           CASE WHEN allocation_basis='unresolved_receipt' THEN NULL
                WHEN allocation_basis='item_amounts_match_total' OR p.pool=0 THEN 0
                ELSE p.pool*100*p.weight/NULLIF(p.weight_sum,0) END AS raw_cents,
           CASE WHEN allocation_basis='unresolved_receipt' THEN NULL
                WHEN allocation_basis='item_amounts_match_total' THEN 0 ELSE p.pool*100 END AS pool_cents
      FROM classified c
      CROSS JOIN LATERAL (VALUES
          ('tax', c.tax_pool, c.tax_weight, c.tax_weight_sum),
          ('adjustment', c.adjustment_pool, c.line_total, c.item_sum)
      ) AS p(kind,pool,weight,weight_sum)
), ranked AS (
    SELECT *, FLOOR(raw_cents) AS base_cents,
           SUM(FLOOR(raw_cents)) OVER (PARTITION BY expense_pk,kind) AS base_sum,
           ROW_NUMBER() OVER (PARTITION BY expense_pk,kind
               ORDER BY raw_cents-FLOOR(raw_cents) DESC,expense_item_id) AS remainder_rank
      FROM shares
), allocated AS (
    SELECT *, (base_cents + CASE WHEN remainder_rank<=pool_cents-base_sum THEN 1 ELSE 0 END)/100 AS allocated_amount
      FROM ranked
)
SELECT expense_item_id,expense_pk,
       (SUM(allocated_amount) FILTER (WHERE kind='tax'))::numeric(18,2) AS allocated_tax,
       (SUM(allocated_amount) FILTER (WHERE kind='adjustment'))::numeric(18,2) AS allocated_adjustment,
       (line_total+COALESCE(SUM(allocated_amount),0))::numeric(18,2) AS budget_total,
       allocation_basis AS budget_allocation_basis,
       allocation_basis='unresolved_receipt' AS budget_allocation_requires_review,
       'receipt-budget-allocation-v1'::text AS budget_allocation_policy
  FROM allocated
 GROUP BY expense_item_id,expense_pk,line_total,allocation_basis;

-- KAN-71: stable consumer-facing analytics views.
-- Fresh bootstrap DDL. These views compose canonical and persisted quality
-- results and transparent budget cost shares. Canonical source data is unchanged.

CREATE OR REPLACE VIEW budget.analytics_expenses AS
SELECT
    e.id AS expense_pk,
    e.source,
    e.order_id,
    e.order_date,
    e.transaction_datetime,
    e.store_name,
    e.account_id,
    a.account_name,
    e.expense_total,
    e.extraction_status,
    r.item_subtotal_status,
    r.item_subtotal_variance,
    r.receipt_total_status,
    r.receipt_total_variance,
    r.category_splits_status,
    r.category_splits_variance,
    COALESCE(r.requires_review, FALSE) AS reconciliation_requires_review,
    q.data_quality_status,
    q.violation_count AS data_quality_violation_count,
    q.violation_rules AS data_quality_violation_rules,
    COALESCE(q.data_quality_requires_review, FALSE) AS data_quality_requires_review,
    (
        COALESCE(r.requires_review, FALSE)
        OR COALESCE(q.data_quality_requires_review, FALSE)
        OR e.extraction_status <> 'complete'
    ) AS requires_review
FROM budget.expenses e
LEFT JOIN budget.accounts a ON a.id = e.account_id
LEFT JOIN budget.expense_reconciliation_status r ON r.expense_pk = e.id
LEFT JOIN budget.expense_data_quality_status q ON q.expense_pk = e.id
WHERE NOT (COALESCE(e.raw_payload, '{}'::jsonb) ? 'duplicate_merge')
  AND NOT (COALESCE(e.raw_payload, '{}'::jsonb) ? 'receipt_deleted');

CREATE OR REPLACE VIEW budget.analytics_expense_items AS
SELECT
    ei.id AS expense_item_id,
    ei.expense_pk,
    e.source,
    e.order_id,
    e.order_date,
    e.transaction_datetime,
    e.store_name,
    e.account_id,
    a.account_name,
    ei.item_name,
    ei.line_total,
    ei.original_line_total,
    COALESCE(ei.budget_category, 'Uncategorized') AS budget_category,
    ec.group_id AS category_group_id,
    cg.group_key AS category_group_key,
    cg.group_name AS category_group_name,
    ei.category_source,
    ei.category_confidence,
    ei.category_requires_review,
    ba.allocated_tax, ba.allocated_adjustment, ba.budget_total,
    ba.budget_allocation_basis, ba.budget_allocation_requires_review,
    ba.budget_allocation_policy
FROM budget.expense_items ei
JOIN budget.analytics_budget_items ba ON ba.expense_item_id=ei.id
JOIN budget.expenses e ON e.id = ei.expense_pk
LEFT JOIN budget.accounts a ON a.id = e.account_id
LEFT JOIN budget.expense_categories ec ON ec.category_name = ei.budget_category
LEFT JOIN budget.category_groups cg ON cg.id = ec.group_id
WHERE NOT (COALESCE(e.raw_payload, '{}'::jsonb) ? 'duplicate_merge')
  AND NOT (COALESCE(e.raw_payload, '{}'::jsonb) ? 'receipt_deleted');

CREATE OR REPLACE VIEW budget.analytics_category_spend AS
SELECT
    COALESCE(e.order_date, e.transaction_datetime::date) AS expense_date,
    COALESCE(ei.budget_category, 'Uncategorized') AS budget_category,
    ec.group_id AS category_group_id,
    cg.group_key AS category_group_key,
    cg.group_name AS category_group_name,
    SUM(ba.budget_total) AS category_amount,
    COUNT(*) AS item_count,
    COUNT(DISTINCT ei.expense_pk) AS expense_count,
    SUM(ei.line_total) AS item_amount,
    SUM(ba.allocated_tax) AS allocated_tax,
    SUM(ba.allocated_adjustment) AS allocated_adjustment,
    COUNT(*) FILTER (WHERE ba.budget_allocation_requires_review) AS allocation_review_count
FROM budget.expense_items ei
JOIN budget.analytics_budget_items ba ON ba.expense_item_id=ei.id
JOIN budget.expenses e ON e.id = ei.expense_pk
LEFT JOIN budget.expense_categories ec ON ec.category_name = ei.budget_category
LEFT JOIN budget.category_groups cg ON cg.id = ec.group_id
WHERE NOT (COALESCE(e.raw_payload, '{}'::jsonb) ? 'duplicate_merge')
  AND NOT (COALESCE(e.raw_payload, '{}'::jsonb) ? 'receipt_deleted')
GROUP BY
    COALESCE(e.order_date, e.transaction_datetime::date),
    COALESCE(ei.budget_category, 'Uncategorized'),
    ec.group_id,
    cg.group_key,
    cg.group_name;

CREATE OR REPLACE VIEW budget.analytics_review_queue AS
SELECT
    ae.expense_pk,
    ae.source,
    ae.order_id,
    ae.order_date,
    ae.transaction_datetime,
    ae.store_name,
    ae.expense_total,
    ae.extraction_status,
    ae.item_subtotal_status,
    ae.item_subtotal_variance,
    ae.receipt_total_status,
    ae.receipt_total_variance,
    ae.category_splits_status,
    ae.category_splits_variance,
    ae.reconciliation_requires_review,
    ae.data_quality_status,
    ae.data_quality_violation_count,
    ae.data_quality_violation_rules,
    ae.data_quality_requires_review,
    ae.requires_review
FROM budget.analytics_expenses ae
WHERE ae.requires_review = TRUE;
