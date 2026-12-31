"""PostgreSQL query and narrowly scoped mutation service for the Ledger UI."""

from __future__ import annotations

import os
import math
import uuid
import re
from urllib.parse import urlparse
from dataclasses import dataclass
from typing import Any, Callable, Optional

from home_budget_pipeline.categorization.logic import normalize_for_match
from ..product_labels import product_name
from ..receipts.catalogue import RECEIPT_CATALOGUE


EXPENSE_SORT_COLUMNS = {
    "expense_pk": "expense_pk",
    "source": "source",
    "order_date": "COALESCE(order_date, transaction_datetime::date)",
    "store_name": "store_name",
    "account_name": "account_name",
    "expense_total": "expense_total",
    "extraction_status": "extraction_status",
    "requires_review": "requires_review",
}

RECEIPT_PROCESSING_SORT_COLUMNS = {
    "source_reference": "source_reference",
    "status": "status",
    "attempts": "attempts",
    "last_attempted_at": "last_attempted_at",
    "completed_at": "completed_at",
    "last_error": "last_error",
}


def processing_month(value: str | None) -> str | None:
    """Validate a source-folder month, with explicit all/unassigned views."""
    if value in (None, "", "all"):
        return None
    if value == "unassigned":
        return value
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value) or value.startswith("0000-"):
        raise ValueError("Month must be YYYY-MM")
    return value


class RecommendationConflict(ValueError):
    """The user must reload before changing a newer receipt item or decision."""


def recommendation_candidate(payload: dict) -> dict:
    """Only a saved recommended product-page candidate can be accepted."""
    decision = payload.get('decision') or {}
    if decision.get('disposition') != 'recommended' or payload.get('blocking_errors'):
        raise ValueError('This collaboration requires review and cannot be accepted')
    candidate = next((c for c in payload.get('search_results', [])
                      if c.get('id') == decision.get('candidate_id')), None)
    if not candidate or not (candidate.get('evidence') or {}).get('product_page'):
        raise ValueError('Recommendation has no recorded product-page evidence')
    title, url = candidate.get('title'), candidate.get('url')
    parsed = urlparse(url or '')
    if not isinstance(title, str) or not title.strip() or parsed.scheme not in {'http', 'https'} or not parsed.netloc:
        raise ValueError('Recommendation has an invalid product title or URL')
    if title != decision.get('candidate_title') or url != decision.get('candidate_url'):
        raise ValueError('Recommendation does not match its recorded candidate')
    confidence = decision.get('confidence')
    if not isinstance(confidence, (int, float)) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
        raise ValueError('Recommendation has an invalid evidence score')
    return candidate


@dataclass(frozen=True)
class Page:
    rows: tuple[dict[str, Any], ...]
    limit: int
    offset: int
    total_count: int | None = None


class LedgerQueryService:
    """Server-side queries over canonical analytics views and review tables."""

    def __init__(self, connect: Optional[Callable[[], object]] = None, accounting_connect=None):
        self._connect = connect or self._default_connect
        self._accounting_connect = accounting_connect

    def receipt_bank_links(self, source_sha256):
        """Resolve confirmed bank allocations by durable receipt identity only."""
        from ..transactions.database import connect
        bank = LedgerQueryService(self._accounting_connect or connect)
        return bank._fetch('''
            SELECT ft.id AS transaction_id, ft.transaction_date, ft.description,
                   ft.amount AS bank_amount, ft.currency, a.nickname AS account,
                   sum(al.amount) AS linked_amount
              FROM accounting.transaction_allocations al
              JOIN accounting.financial_transactions ft ON ft.id=al.transaction_id
              LEFT JOIN accounting.accounts a ON a.id=ft.account_id
             WHERE al.receipt_source_sha256=%s
             GROUP BY ft.id,a.nickname
             ORDER BY ft.transaction_date DESC,ft.id DESC
        ''', (source_sha256,))

    def receipt_allocation(self, source_sha256):
        from .allocation_corrections import read
        return read(self._connect, source_sha256)

    def receipt_review(self, source_sha256):
        from .receipt_review import read
        return read(self._connect,source_sha256)

    def save_receipt_review(self, source_sha256, expected_version, approved, *, actor_user, actor_email=None):
        from .receipt_review import save
        return save(self._connect,source_sha256,expected_version,approved,actor_user=actor_user,actor_email=actor_email)

    def correct_receipt_allocation(self, source_sha256, expected_version, plan, *, actor_user, actor_email=None):
        from .allocation_corrections import correct
        return correct(self._connect, source_sha256, expected_version, plan,
                       actor_user=actor_user, actor_email=actor_email)

    @staticmethod
    def _default_connect():
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row)

    def _fetch(self, sql: str, params: tuple[Any, ...] = ()) -> tuple[dict[str, Any], ...]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(sql, params)
                rows = cur.fetchall()
                if rows and isinstance(rows[0], dict):
                    return tuple(rows)
                columns = [item[0] for item in cur.description]
                return tuple(dict(zip(columns, row)) for row in rows)
        finally:
            conn.close()

    def analytics_expenses(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        source: Optional[str] = None,
        merchant: Optional[str] = None,
        requires_review: Optional[bool] = None,
        sort: str = "order_date",
        direction: str = "desc",
    ) -> Page:
        sort_expression = EXPENSE_SORT_COLUMNS.get(sort, EXPENSE_SORT_COLUMNS["order_date"])
        sort_direction = "ASC" if direction.lower() == "asc" else "DESC"
        where: list[str] = []
        params: list[Any] = []
        if source:
            where.append("source = %s")
            params.append(source)
        if merchant:
            where.append("store_name ILIKE %s")
            params.append(f"%{merchant}%")
        if requires_review is not None:
            where.append("requires_review = %s")
            params.append(requires_review)
        predicate = " WHERE " + " AND ".join(where) if where else ""
        count_sql = f"""
            SELECT COUNT(*) AS total_count
              FROM budget.analytics_expenses
              {predicate}
        """
        count_rows = self._fetch(count_sql, tuple(params))
        total_count = int(count_rows[0]["total_count"])
        sql = f"""
            SELECT expense_pk, source, order_date, transaction_datetime, store_name,
                   account_name, expense_total, extraction_status, requires_review
              FROM budget.analytics_expenses
              {predicate}
             ORDER BY {sort_expression} {sort_direction} NULLS LAST,
                      expense_pk {sort_direction}
             LIMIT %s OFFSET %s
        """
        params.extend([limit, offset])
        rows = self._fetch(sql, tuple(params))
        return Page(rows, limit, offset, total_count)

    def category_spend(self, *, limit: int = 100, offset: int = 0) -> Page:
        sql = """
            SELECT expense_date, budget_category, category_group_name,
                   category_amount, item_count, expense_count,
                   item_amount, allocated_tax, allocated_adjustment, allocation_review_count
              FROM budget.analytics_category_spend
             ORDER BY expense_date DESC NULLS LAST, category_amount DESC
             LIMIT %s OFFSET %s
        """
        return Page(self._fetch(sql, (limit, offset)), limit, offset)

    def review_queue(self, *, limit: int = 50, offset: int = 0) -> Page:
        sql = """
            SELECT expense_pk, source, order_date, transaction_datetime, store_name,
                   expense_total, extraction_status, data_quality_status,
                   data_quality_violation_count, requires_review
              FROM budget.analytics_review_queue
             ORDER BY COALESCE(order_date, transaction_datetime::date) DESC NULLS LAST, expense_pk DESC
             LIMIT %s OFFSET %s
        """
        return Page(self._fetch(sql, (limit, offset)), limit, offset)

    def extraction_audit(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        status: Optional[str] = None,
        max_items: int = 4,
    ) -> Page:
        where = "WHERE NOT (COALESCE(e.raw_payload, '{}'::jsonb) ? 'receipt_deleted')"
        if status:
            where += " AND e.extraction_status = %s"
        params: list[Any] = [status] if status else []
        sql = f"""
            SELECT e.id AS expense_pk,
                   (SELECT MIN(re.id) FROM budget.receipt_evidence re
                     WHERE re.expense_pk = e.id) AS evidence_id,
                   e.source,
                   e.source_reference, e.order_date, e.store_name,
                   e.expense_total, e.extraction_status,
                   COUNT(i.id) AS item_count
              FROM budget.expenses e
              LEFT JOIN budget.expense_items i ON i.expense_pk = e.id
              {where}
             GROUP BY e.id, e.source, e.source_reference, e.order_date,
                      e.store_name, e.expense_total, e.extraction_status
            HAVING COUNT(i.id) <= %s
             ORDER BY item_count, e.order_date DESC NULLS LAST, e.id DESC
             LIMIT %s OFFSET %s
        """
        params.extend([max_items, limit, offset])
        return Page(self._fetch(sql, tuple(params)), limit, offset)

    def receipt_source_comparison(self, evidence):
        """Compare a poor scan with a reconciled matching purchase, read-only."""
        from ..receipts.scan_completeness import compare
        from ..receipts.allocation import assess
        timestamp=evidence.get('transaction_datetime')
        merchant=evidence.get('merchant')
        if not timestamp or not merchant or str(timestamp)[11:19] in ('00:00:00',''):
            return None
        rows=self._fetch("""
            SELECT re.source_sha256,re.source_reference,re.expense_pk,
                   e.receipt_item_subtotal AS subtotal,
                   COALESCE(e.receipt_gst,0)+COALESCE(e.receipt_pst,0) AS tax,
                   e.expense_total AS total,e.raw_payload->'items' AS items,
                   (SELECT SUM(i.line_total) FROM budget.expense_items i
                     WHERE i.expense_pk=e.id) AS canonical_item_sum
              FROM budget.receipt_evidence re JOIN budget.expenses e ON e.id=re.expense_pk
             WHERE re.source_sha256<>%s AND re.transaction_datetime=%s
               AND lower(trim(re.merchant))=lower(trim(%s))
               AND (re.card_last4 IS NULL OR %s::text IS NULL OR re.card_last4=%s)
               AND re.extraction_status='complete'
               AND NOT (COALESCE(re.raw_payload,'{}'::jsonb) ? 'receipt_deleted')
               AND NOT (COALESCE(re.raw_payload,'{}'::jsonb) ? 'duplicate_merge')
               AND COALESCE(re.raw_payload->>'source_archived','false')<>'true'
               AND NOT (COALESCE(e.raw_payload,'{}'::jsonb) ? 'receipt_deleted')
               AND NOT (COALESCE(e.raw_payload,'{}'::jsonb) ? 'duplicate_merge')
             ORDER BY e.id LIMIT 20
        """,(evidence['source_sha256'],timestamp,merchant,evidence.get('card_last4'),evidence.get('card_last4')))
        comparisons=[]
        for row in rows:
            items=row.get('items') or []
            if (not items or row.get('canonical_item_sum')!=row.get('subtotal')
                    or not assess(items,row['subtotal'],row['tax'],row['total'])['reconciled']):
                continue
            comparison=compare(items,evidence.get('page_text') or [evidence.get('raw_text') or ''],
                               (evidence.get('raw_payload') or {}).get('items') or [])
            if comparison['coverage']<.5:
                continue
            comparisons.append({**comparison,'reference_sha256':row['source_sha256'],
                'reference_expense_pk':row['expense_pk'],'reference_source':row['source_reference']})
        return max(comparisons,key=lambda r:r['coverage']) if comparisons else None

    def expense_detail(self, expense_pk: int) -> dict[str, Any] | None:
        rows = self._fetch(
            """
            SELECT a.*, e.raw_payload->'items' AS source_items,
                   e.raw_payload->>'ocr_text' AS source_text,
                   COALESCE(re.merchant,a.store_name) AS merchant,
                   COALESCE(re.raw_payload->>'store',e.raw_payload->>'store') AS store,
                   COALESCE(re.raw_payload->>'store_address',e.raw_payload->>'store_address') AS store_address,
                   COALESCE(re.raw_payload->>'store_phone',e.raw_payload->>'store_phone') AS store_phone,
                   COALESCE(re.raw_payload->>'tax_registration_number',e.raw_payload->>'tax_registration_number') AS tax_registration_number
              FROM budget.analytics_expenses a
              JOIN budget.expenses e ON e.id=a.expense_pk
              LEFT JOIN LATERAL (
                  SELECT merchant,raw_payload FROM budget.receipt_evidence
                   WHERE expense_pk=a.expense_pk
                     AND NOT (COALESCE(raw_payload, '{}'::jsonb) ? 'receipt_deleted')
                     AND (raw_payload->>'store' IS NOT NULL
                        OR raw_payload->>'store_address' IS NOT NULL
                        OR raw_payload->>'store_phone' IS NOT NULL
                        OR raw_payload->>'tax_registration_number' IS NOT NULL)
                   ORDER BY is_primary_source DESC,updated_at DESC,id DESC LIMIT 1
              ) re ON TRUE
             WHERE a.expense_pk = %s
            """,
            (expense_pk,),
        )
        if not rows:
            return None
        expense = dict(rows[0])
        expense["items"] = self._fetch(
            """
            SELECT a.expense_item_id, a.item_name, i.product_description, i.product_url,
                   i.budget_category AS stored_budget_category,
                   a.line_total, a.original_line_total, a.budget_category,
                   a.allocated_tax, a.allocated_adjustment, a.budget_total,
                   a.budget_allocation_basis, a.budget_allocation_requires_review, a.budget_allocation_policy,
                   a.category_group_name, a.category_source,
                   a.category_confidence, a.category_requires_review
              FROM budget.analytics_expense_items a
              JOIN budget.expense_items i ON i.id = a.expense_item_id
             WHERE a.expense_pk = %s
             ORDER BY a.expense_item_id
            """,
            (expense_pk,),
        )
        from ..receipts.item_codes import item_identity
        from ..receipts.departments import item_department
        source_items = expense.pop('source_items', None)
        source_text = expense.pop('source_text', None)
        from ..receipts.item_order import source_order
        expense['items']=source_order(expense['items'],source_items)
        expense["items"] = tuple(
            {**item, **item_identity(item, expense.get('merchant') or expense.get('store_name'), source_items, source_text),
             'department': item_department(item, source_items)}
            for item in expense["items"]
        )
        expense["evidence"] = self._fetch(
            """
            SELECT id, evidence_type, source_reference, transaction_datetime,
                   merchant, receipt_id, total, extraction_status,
                   extraction_confidence, card_last4, raw_payload->>'store' AS store,
                   raw_payload->>'store_address' AS store_address,
                   raw_payload->>'store_phone' AS store_phone,
                   raw_payload->>'tax_registration_number' AS tax_registration_number, has_handwritten_notes,
                   has_category_markup
              FROM budget.receipt_evidence
             WHERE expense_pk = %s
             ORDER BY is_primary_source DESC, id
            """,
            (expense_pk,),
        )
        return expense

    def save_item_description(self, expense_item_id: int, description: Optional[str], product_url: Optional[str], *, actor_user: str, actor_email: Optional[str] = None) -> dict[str, Any]:
        description = description.strip() if description and description.strip() else None
        product_url = product_url.strip() if product_url and product_url.strip() else None
        if product_url and not product_url.startswith(("https://", "http://")):
            raise ValueError("product URL must start with http:// or https://")
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT product_description, product_url FROM budget.expense_items WHERE id = %s FOR UPDATE", (expense_item_id,))
                row = cur.fetchone()
                if row is None:
                    raise LookupError("expense item not found")
                old = row["product_description"] if isinstance(row, dict) else row[0]
                old_url = row["product_url"] if isinstance(row, dict) else row[1]
                cur.execute("UPDATE budget.expense_items SET product_description = %s, product_url = %s, updated_at = NOW() WHERE id = %s", (description, product_url, expense_item_id))
                cur.execute(
                    """INSERT INTO budget.expense_item_description_audit
                       (expense_item_id, actor_user, actor_email, old_description, new_description, old_url, new_url)
                       VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (expense_item_id, actor_user, actor_email, old, description, old_url, product_url),
                )
                audit = cur.fetchone()
                audit_id = audit["id"] if isinstance(audit, dict) else audit[0]
            conn.commit()
            return {"expense_item_id": expense_item_id, "product_description": description, "product_url": product_url, "audit_id": audit_id}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def accept_product_recommendation(self, source_sha256: str, expense_item_id: int,
                                     collaboration_id: int, *, expected_description: Optional[str],
                                     expected_url: Optional[str], actor_user: str,
                                     actor_email: Optional[str] = None) -> dict[str, Any]:
        """Apply one saved candidate atomically, with correction audit and lineage."""
        from psycopg.types.json import Jsonb
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute("""SELECT i.id,i.product_description, i.product_url, i.item_name,
                    i.budget_category,i.category_source,i.category_rationale,e.source,e.store_name,r.source_reference
                    FROM budget.expense_items i JOIN budget.expenses e ON e.id=i.expense_pk
                    JOIN ingest.receipts r ON r.source_sha256=%s
                    WHERE i.id=%s AND EXISTS (SELECT 1 FROM budget.receipt_evidence e
                        WHERE e.source_sha256=r.source_sha256 AND e.expense_pk=i.expense_pk)
                    FOR UPDATE OF i""", (source_sha256, expense_item_id))
                item = cur.fetchone()
                if item is None:
                    raise LookupError('Receipt item not found')
                cur.execute("""SELECT id, run_uuid, payload FROM enrichment.receipt_collaborations
                    WHERE expense_item_id=%s ORDER BY completed_at DESC,id DESC LIMIT 1 FOR UPDATE""",
                    (expense_item_id,))
                collaboration = cur.fetchone()
                if not collaboration or collaboration['id'] != collaboration_id:
                    raise RecommendationConflict('Recommendation changed; reload the receipt')
                candidate = recommendation_candidate(collaboration['payload'])
                description = product_name(candidate['title'], candidate['url'])
                cur.execute("""SELECT payload FROM lineage.receipt_events WHERE source_sha256=%s
                    AND payload->>'event'='product_recommendation_accepted'
                    AND payload->>'collaboration_id'=%s ORDER BY occurred_at DESC,id DESC LIMIT 1""",
                    (source_sha256, str(collaboration_id)))
                previous = cur.fetchone()
                if previous:
                    if item['product_url'] != candidate['url'] or item['product_description'] not in {candidate['title'], description}:
                        raise RecommendationConflict('Item changed after acceptance; reload and review it')
                    conn.commit()
                    return {'expense_item_id': expense_item_id, 'audit_id': previous['payload']['audit_id'],
                            'product_description': item['product_description'], 'product_url': candidate['url'],
                            'already_accepted': True}
                if (item['product_description'], item['product_url']) != (expected_description, expected_url):
                    raise RecommendationConflict('Item description changed; reload the receipt')
                cur.execute("""UPDATE budget.expense_items SET product_description=%s,product_url=%s,
                    updated_at=NOW() WHERE id=%s""", (description, candidate['url'], expense_item_id))
                from .product_categories import apply_category
                category_change = apply_category(cur, item, description)
                cur.execute("""INSERT INTO budget.expense_item_description_audit
                    (expense_item_id,actor_user,actor_email,old_description,new_description,old_url,new_url)
                    VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                    (expense_item_id, actor_user, actor_email, item['product_description'], description,
                     item['product_url'], candidate['url']))
                audit_id = cur.fetchone()['id']
                query = candidate.get('query') or candidate.get('search_query') or ''
                confidence = collaboration['payload']['decision']['confidence']
                cur.execute("""INSERT INTO budget.product_enrichment_results
                    (expense_item_id,provider,search_query,candidate_title,candidate_url,confidence,status)
                    VALUES (%s,'collaboration-review',%s,%s,%s,%s,'accepted')
                    ON CONFLICT (expense_item_id) DO UPDATE SET provider=EXCLUDED.provider,
                    search_query=EXCLUDED.search_query,candidate_title=EXCLUDED.candidate_title,
                    candidate_url=EXCLUDED.candidate_url,confidence=EXCLUDED.confidence,
                    status='accepted',searched_at=NOW()""",
                    (expense_item_id, query, candidate['title'], candidate['url'], confidence))
                from ..product_enrichment import normalized_cache_item_name, retailer_domain
                domain = retailer_domain(item['store_name'])
                if domain:
                    cur.execute('''INSERT INTO enrichment.product_cache
                        (merchant_key,receipt_text_norm,product_description,product_url,provider,search_query,confidence,status)
                        VALUES (%s,%s,%s,%s,'collaboration-review',%s,%s,'accepted')
                        ON CONFLICT (merchant_key,receipt_text_norm) DO UPDATE SET
                        product_description=EXCLUDED.product_description,product_url=EXCLUDED.product_url,
                        provider=EXCLUDED.provider,search_query=EXCLUDED.search_query,
                        confidence=EXCLUDED.confidence,status='accepted',last_used_at=NOW(),
                        use_count=enrichment.product_cache.use_count+1''', (domain, normalized_cache_item_name(item['item_name']), description, candidate['url'], query, confidence))
                event = {'event': 'product_recommendation_accepted', 'collaboration_id': collaboration_id,
                         'run_uuid': str(collaboration['run_uuid']), 'item_id': expense_item_id,
                         'audit_id': audit_id, 'actor_user': actor_user, 'actor_email': actor_email,
                         'candidate_id': candidate['id'], 'product_description': description,
                         'product_url': candidate['url'], 'confidence': confidence,
                         'category_change': category_change}
                cur.execute("""INSERT INTO lineage.receipt_events
                    (id,source_sha256,source_reference,payload) VALUES (%s,%s,%s,%s)""",
                    (uuid.uuid4(), source_sha256, item['source_reference'], Jsonb(event)))
            conn.commit()
            return {'expense_item_id': expense_item_id, 'product_description': description,
                    'product_url': candidate['url'], 'audit_id': audit_id, 'already_accepted': False}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def refresh_receipt_items(self, source_sha256: str, *, actor_user: str,
                              actor_email: Optional[str] = None) -> dict[str, int]:
        """Apply accepted exact cache matches and deterministic categories on one receipt."""
        from psycopg.types.json import Jsonb
        from ..product_enrichment import retailer_domain, normalized_cache_item_name, candidate_evidence
        from .product_categories import apply_category
        conn = self._connect()
        stats = {'products_applied': 0, 'categories_applied': 0, 'products_pending': 0}
        try:
            with conn.cursor() as cur:
                cur.execute('SELECT source_reference FROM ingest.receipts WHERE source_sha256=%s', (source_sha256,))
                receipt = cur.fetchone()
                if receipt is None:
                    raise LookupError('Receipt not found')
                cur.execute('''SELECT i.*,e.source,e.store_name,e.raw_payload->'items' AS receipt_source_items
                    FROM budget.expense_items i
                    JOIN budget.expenses e ON e.id=i.expense_pk WHERE EXISTS
                    (SELECT 1 FROM budget.receipt_evidence re WHERE re.expense_pk=i.expense_pk
                        AND re.source_sha256=%s) ORDER BY i.id FOR UPDATE OF i''', (source_sha256,))
                items = cur.fetchall()
                from ..receipts.departments import item_department
                for item in items:
                    item['department'] = item_department(item, item.get('receipt_source_items'))
                    product_change = None
                    description = item.get('product_description') or ''
                    domain = retailer_domain(item['store_name'])
                    # A saved per-item review takes precedence over an inherited cache match.
                    if not description and not item.get('product_url') and domain:
                        cur.execute('SELECT 1 FROM enrichment.receipt_collaborations WHERE expense_item_id=%s LIMIT 1', (item['id'],))
                        reviewed = cur.fetchone()
                        cur.execute('''SELECT product_description,product_url,confidence,search_query
                            FROM enrichment.product_cache WHERE merchant_key=%s AND receipt_text_norm=%s
                            AND status='accepted' ''', (domain, normalized_cache_item_name(item['item_name'])))
                        cached = cur.fetchone()
                        if cached and not reviewed and cached['confidence'] is not None and float(cached['confidence']) >= .85:
                            evidence = candidate_evidence(item['item_name'], domain, cached['product_description'], cached['product_url'])
                            if evidence['product_page'] and evidence['confidence'] >= .85:
                                description = product_name(cached['product_description'], cached['product_url'])
                                cur.execute('''UPDATE budget.expense_items SET product_description=%s,
                                    product_url=%s,updated_at=NOW() WHERE id=%s''', (description, cached['product_url'], item['id']))
                                cur.execute('''INSERT INTO budget.expense_item_description_audit
                                    (expense_item_id,actor_user,actor_email,old_description,new_description,old_url,new_url)
                                    VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id''',
                                    (item['id'], actor_user, actor_email, item.get('product_description'), description,
                                     item.get('product_url'), cached['product_url']))
                                audit_id = cur.fetchone()['id']
                                cur.execute('''INSERT INTO budget.product_enrichment_results
                                    (expense_item_id,provider,search_query,candidate_title,candidate_url,confidence,status)
                                    VALUES (%s,'accepted-cache',%s,%s,%s,%s,'accepted')
                                    ON CONFLICT (expense_item_id) DO UPDATE SET provider=EXCLUDED.provider,
                                    search_query=EXCLUDED.search_query,candidate_title=EXCLUDED.candidate_title,
                                    candidate_url=EXCLUDED.candidate_url,confidence=EXCLUDED.confidence,
                                    status='accepted',searched_at=NOW()''', (item['id'], cached['search_query'],
                                    cached['product_description'], cached['product_url'], evidence['confidence']))
                                product_change = {'description': description, 'url': cached['product_url'],
                                                  'audit_id': audit_id, 'evidence': evidence,
                                                  'merchant_key': domain, 'receipt_text_norm': normalized_cache_item_name(item['item_name'])}
                                stats['products_applied'] += 1
                    category_change = apply_category(cur, item, description)
                    stats['categories_applied'] += int(category_change is not None)
                    stats['products_pending'] += int(not description)
                    if product_change or category_change:
                        cur.execute('''INSERT INTO lineage.receipt_events
                            (id,source_sha256,source_reference,payload) VALUES (%s,%s,%s,%s)''',
                            (uuid.uuid4(), source_sha256, receipt['source_reference'], Jsonb({
                                'event': 'receipt_item_refreshed', 'item_id': item['id'],
                                'actor_user': actor_user, 'actor_email': actor_email,
                                'product_change': product_change, 'category_change': category_change})))
            conn.commit()
            return stats
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def active_categories(self) -> tuple[str, ...]:
        rows = self._fetch(
            """
            SELECT category_name
              FROM budget.expense_categories
             WHERE is_active = TRUE
             ORDER BY sort_order, category_name
            """
        )
        return tuple(str(row["category_name"]) for row in rows)

    def category_rules(self, *, search: Optional[str] = None) -> tuple[dict[str, Any], ...]:
        predicate = ""
        params: tuple[Any, ...] = ()
        if search:
            predicate = """
             WHERE match_text ILIKE %s OR merchant ILIKE %s
                OR source ILIKE %s OR category_name ILIKE %s
            """
            term = f"%{search}%"
            params = (term, term, term, term)
        return self._fetch(
            f"""
            SELECT id, source, merchant, match_type, match_text, category_name,
                   priority, is_active, provenance, is_approved, updated_at
              FROM budget.expense_category_mappings
              {predicate}
             ORDER BY is_active DESC, priority, lower(match_text), id
             LIMIT 500
            """,
            params,
        )

    def category_rule_audit(self, *, limit: int = 100) -> tuple[dict[str, Any], ...]:
        return self._fetch(
            """
            SELECT id, mapping_id, actor_user, actor_email, action, match_text,
                   source, merchant, old_category, new_category,
                   affected_item_count, created_at
              FROM budget.expense_category_mapping_audit
             ORDER BY created_at DESC, id DESC
             LIMIT %s
            """,
            (limit,),
        )

    def save_category_rule(
        self,
        *,
        rule_id: Optional[int],
        source: Optional[str],
        merchant: Optional[str],
        match_type: str,
        match_text: str,
        category: str,
        priority: int,
        is_active: bool,
        actor_user: str,
        actor_email: Optional[str] = None,
    ) -> dict[str, Any]:
        normalized = normalize_for_match(match_text)
        if not normalized:
            raise ValueError("match text must contain letters or numbers")
        if match_type not in {"exact", "contains"}:
            raise ValueError("match type must be exact or contains")
        source = source.strip() if source and source.strip() else None
        merchant = merchant.strip() if merchant and merchant.strip() else None
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM budget.expense_categories WHERE category_name = %s AND is_active = TRUE",
                    (category,),
                )
                if cur.fetchone() is None:
                    raise ValueError("category is not active")
                existing = None
                if rule_id is not None:
                    cur.execute(
                        """
                        SELECT id, category_name, is_active
                          FROM budget.expense_category_mappings WHERE id = %s
                        """,
                        (rule_id,),
                    )
                    existing = cur.fetchone()
                    if existing is None:
                        raise LookupError("category rule not found")
                    old_category = existing["category_name"] if isinstance(existing, dict) else existing[1]
                    cur.execute(
                        """
                        UPDATE budget.expense_category_mappings
                           SET source = %s, merchant = %s, match_type = %s,
                               match_text = %s, category_name = %s, priority = %s,
                               is_active = %s, provenance = 'manual', is_approved = TRUE,
                               notes = 'Managed from Ledger category rules', updated_at = NOW()
                         WHERE id = %s RETURNING id
                        """,
                        (source, merchant, match_type, normalized, category, priority, is_active, rule_id),
                    )
                    mapping_id = rule_id
                    action = "changed" if is_active else "disabled"
                else:
                    old_category = None
                    cur.execute(
                        """
                        INSERT INTO budget.expense_category_mappings (
                            source, merchant, match_type, match_text, category_name,
                            priority, is_active, provenance, is_approved, notes
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'manual', TRUE,
                                  'Managed from Ledger category rules')
                        RETURNING id
                        """,
                        (source, merchant, match_type, normalized, category, priority, is_active),
                    )
                    created = cur.fetchone()
                    mapping_id = created["id"] if isinstance(created, dict) else created[0]
                    action = "created" if is_active else "disabled"

                affected_items = 0
                if is_active:
                    operator = "=" if match_type == "exact" else "LIKE"
                    comparison = normalized if match_type == "exact" else f"%{normalized}%"
                    cur.execute(
                        f"""
                        UPDATE budget.expense_items i
                           SET budget_category = %s, category_source = 'rule',
                               category_confidence = 1,
                               category_rationale = 'human-approved category rule',
                               category_requires_review = FALSE, categorized_at = NOW(),
                               updated_at = NOW()
                          FROM budget.expenses e
                         WHERE e.id = i.expense_pk
                           AND COALESCE(i.category_source,'') <> 'manual'
                           AND trim(lower(regexp_replace(i.item_name, '[^a-zA-Z0-9]+', ' ', 'g'))) {operator} %s
                           AND (%s::text IS NULL OR e.source = %s::text)
                           AND (%s::text IS NULL OR lower(trim(e.store_name)) = lower(trim(%s::text)))
                        """,
                        (category, comparison, source, source, merchant, merchant),
                    )
                    affected_items = cur.rowcount
                cur.execute(
                    """
                    INSERT INTO budget.expense_category_mapping_audit (
                        mapping_id, actor_user, actor_email, action, item_name,
                        match_text, source, merchant, old_category, new_category,
                        affected_item_count
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (mapping_id, actor_user, actor_email, action, match_text,
                     normalized, source, merchant, old_category, category, affected_items),
                )
                audit = cur.fetchone()
                audit_id = audit["id"] if isinstance(audit, dict) else audit[0]
            conn.commit()
            return {"mapping_id": mapping_id, "audit_id": audit_id, "affected_items": affected_items}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def set_receipt_merchant(self, source_sha256, merchant, *, expected_merchant, actor_user, actor_email=None):
        """Use the existing audited manual identity workflow for a GUI edit."""
        from ..receipts.identity_review import state,version,valid_output,apply_plan,POLICY
        conn=self._connect()
        try:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('budget.receipt-duplicates'))")
            row=conn.execute('''SELECT expense_pk FROM budget.receipt_evidence WHERE source_sha256=%s
                AND NOT (COALESCE(raw_payload,'{}'::jsonb) ? 'receipt_deleted')
                AND NOT (COALESCE(raw_payload,'{}'::jsonb) ? 'duplicate_merge')
                AND COALESCE(raw_payload->>'source_archived','false')<>'true' ''',(source_sha256,)).fetchone()
            if not row or not row['expense_pk']:raise LookupError('Active receipt expense not found')
            before=state(conn,[row['expense_pk']],lock=True)
            source=next(e for e in before['evidence'] if e['source_sha256']==source_sha256)
            if (source['merchant'] or before['expenses'][0]['store_name'])!=expected_merchant:
                raise ValueError('Merchant changed since this page loaded; reload before saving')
            reason='Merchant edited explicitly in Ledger'
            output=valid_output({'merchant':merchant,'store':None,'seller':None,'evidence':[reason]})
            plan={'review_id':str(uuid.uuid4()),'version':version(before),'before':before,
                  'policy':POLICY,'mode':'manual','reviewer':actor_user,'actor_email':actor_email,
                  'reason':reason,'decisions':[{'expense':row['expense_pk'],'source':source,'output':output}]}
            apply_plan(conn,plan,actor_user)
            conn.commit()
            return {'merchant':output['merchant'],'review_id':plan['review_id']}
        except Exception:
            conn.rollback();raise
        finally:conn.close()

    def set_item_category(self, expense_item_id, category, *, expected_category, actor_user, actor_email=None):
        return self.set_item_categories([{'expense_item_id':expense_item_id,'category':category,
            'expected_category':expected_category}], actor_user=actor_user,actor_email=actor_email)['items'][0]

    def set_item_categories(self, assignments, *, actor_user, actor_email=None):
        """Atomically assign selected rows; no reusable mappings or partial saves."""
        if not assignments or len(assignments)>500 or len({r['expense_item_id'] for r in assignments})!=len(assignments):
            raise ValueError('Choose between 1 and 500 distinct items')
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                results=[self._assign_item_category(cur, **row,actor_user=actor_user,actor_email=actor_email)
                         for row in sorted(assignments,key=lambda r:r['expense_item_id'])]
            conn.commit()
            return {'items':results,'affected_items':len(results)}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _assign_item_category(cur, expense_item_id, category, expected_category, actor_user, actor_email):
        cur.execute('''SELECT i.budget_category,i.category_source FROM budget.expense_items i
            JOIN budget.expenses e ON e.id=i.expense_pk WHERE i.id=%s
            AND NOT (COALESCE(e.raw_payload,'{}'::jsonb) ? 'receipt_deleted')
            AND NOT (COALESCE(e.raw_payload,'{}'::jsonb) ? 'duplicate_merge')
            FOR UPDATE OF i''', (expense_item_id,))
        row = cur.fetchone()
        if row is None:
            raise LookupError('expense item not found or receipt is inactive')
        old = row['budget_category'] if isinstance(row,dict) else row[0]
        old_source = row['category_source'] if isinstance(row,dict) else row[1]
        if old != expected_category:
            raise ValueError('Category changed since this page loaded; reload before saving')
        cur.execute('SELECT g.group_name FROM budget.expense_categories c LEFT JOIN budget.category_groups g ON g.id=c.group_id WHERE c.category_name=%s AND c.is_active=TRUE', (category,))
        group = cur.fetchone()
        if group is None:
            raise ValueError('category is not active')
        cur.execute('''UPDATE budget.expense_items SET budget_category=%s,category_source='manual',
            category_confidence=1,category_rationale='Set for this receipt item',
            category_requires_review=FALSE,categorized_at=NOW(),updated_at=NOW() WHERE id=%s''', (category,expense_item_id))
        cur.execute('''INSERT INTO budget.expense_item_category_audit
            (expense_item_id,actor_user,actor_email,old_category,new_category,old_category_source)
            VALUES (%s,%s,%s,%s,%s,%s) RETURNING id''',
            (expense_item_id,actor_user,actor_email,old,category,old_source))
        audit = cur.fetchone()
        return {'expense_item_id':expense_item_id,'category':category,'affected_items':1,
                'category_group_name':group['group_name'] if isinstance(group,dict) else group[0],
                'audit_id':audit['id'] if isinstance(audit,dict) else audit[0]}

    def save_category_override(
        self,
        expense_item_id: int,
        category: str,
        *,
        actor_user: str,
        actor_email: Optional[str] = None,
    ) -> dict[str, Any]:
        """Create an approved exact rule and apply it to matching imported items."""
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT i.item_name, i.item_name_norm, e.source, e.store_name,
                           i.budget_category
                      FROM budget.expense_items i
                      JOIN budget.expenses e ON e.id = i.expense_pk
                     WHERE i.id = %s
                    """,
                    (expense_item_id,),
                )
                row = cur.fetchone()
                if row is None:
                    raise LookupError("expense item not found")
                if isinstance(row, dict):
                    item_name = row["item_name"]
                    item_name_norm = normalize_for_match(str(item_name))
                    source = row["source"]
                    merchant = row["store_name"]
                    old_category = row["budget_category"]
                else:
                    item_name, _, source, merchant, old_category = row
                    item_name_norm = normalize_for_match(str(item_name))

                cur.execute(
                    """
                    SELECT 1
                      FROM budget.expense_categories
                     WHERE category_name = %s AND is_active = TRUE
                    """,
                    (category,),
                )
                if cur.fetchone() is None:
                    raise ValueError("category is not active")

                cur.execute(
                    """
                    SELECT id, category_name
                      FROM budget.expense_category_mappings
                     WHERE COALESCE(lower(trim(source)), '') = COALESCE(lower(trim(%s)), '')
                       AND COALESCE(lower(trim(merchant)), '') = COALESCE(lower(trim(%s)), '')
                       AND match_type = 'exact'
                       AND lower(trim(match_text)) = lower(trim(%s))
                    """,
                    (source, merchant, item_name_norm),
                )
                existing_mapping = cur.fetchone()
                if existing_mapping is None:
                    action = "created"
                else:
                    action = "changed"

                cur.execute(
                    """
                    INSERT INTO budget.expense_category_mappings (
                        source, merchant, match_type, match_text, category_name,
                        priority, is_active, provenance, is_approved, notes
                    )
                    VALUES (%s, %s, 'exact', %s, %s, 10, TRUE, 'manual', TRUE,
                            'Created from Ledger expense item category override')
                    ON CONFLICT (
                        (COALESCE(lower(trim(source)), '')),
                        (COALESCE(lower(trim(merchant)), '')),
                        match_type,
                        (lower(trim(match_text)))
                    )
                    DO UPDATE SET
                        category_name = EXCLUDED.category_name,
                        priority = EXCLUDED.priority,
                        is_active = TRUE,
                        provenance = 'manual',
                        is_approved = TRUE,
                        notes = EXCLUDED.notes,
                        updated_at = NOW()
                    RETURNING id
                    """,
                    (source, merchant, item_name_norm, category),
                )
                mapping_row = cur.fetchone()
                mapping_id = mapping_row["id"] if isinstance(mapping_row, dict) else mapping_row[0]

                cur.execute(
                    """
                    UPDATE budget.expense_items i
                       SET budget_category = %s,
                           category_source = 'rule',
                           category_confidence = 1,
                           category_rationale = 'human-approved category override',
                           category_requires_review = FALSE,
                           categorized_at = NOW(),
                           updated_at = NOW()
                      FROM budget.expenses e
                     WHERE e.id = i.expense_pk
                       AND COALESCE(i.category_source,'') <> 'manual'
                       AND trim(lower(regexp_replace(i.item_name, '[^a-zA-Z0-9]+', ' ', 'g'))) = %s
                       AND e.source IS NOT DISTINCT FROM %s
                       AND lower(trim(e.store_name)) IS NOT DISTINCT FROM lower(trim(%s))
                    """,
                    (category, item_name_norm, source, merchant),
                )
                affected_items = cur.rowcount
                cur.execute(
                    """
                    INSERT INTO budget.expense_category_mapping_audit (
                        mapping_id, expense_item_id, actor_user, actor_email, action,
                        item_name, match_text, source, merchant, old_category,
                        new_category, affected_item_count
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id, created_at
                    """,
                    (
                        mapping_id, expense_item_id, actor_user, actor_email, action,
                        item_name, item_name_norm, source, merchant,
                        old_category, category, affected_items,
                    ),
                )
                audit_row = cur.fetchone()
                if isinstance(audit_row, dict):
                    audit_id, audited_at = audit_row["id"], audit_row["created_at"]
                else:
                    audit_id, audited_at = audit_row
            conn.commit()
            return {
                "mapping_id": mapping_id,
                "audit_id": audit_id,
                "audited_at": audited_at,
                "item_name": item_name,
                "category": category,
                "affected_items": affected_items,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def receipt_evidence(self, evidence_id: int) -> dict[str, Any] | None:
        rows = self._fetch(
            """
            SELECT id, expense_pk, evidence_type, source_reference, source_sha256, raw_payload, mime_type,
                   transaction_datetime, merchant, receipt_id, total,
                   payment_method, card_last4, raw_payload->>'store' AS store,
                   raw_payload->>'store_address' AS store_address,
                   raw_payload->>'store_phone' AS store_phone,
                   raw_payload->>'tax_registration_number' AS tax_registration_number, extraction_status,
                   extraction_confidence, raw_text, page_text,
                   raw_payload->'receipt'->'possible_duplicate_expense_pks' AS possible_duplicate_expense_pks,
                   has_handwritten_notes, has_category_markup
              FROM budget.receipt_evidence
             WHERE id = %s
            """,
            (evidence_id,),
        )
        return dict(rows[0]) if rows else None

    def receipt_recommendations(self, source_sha256: str, item_ids: list[int]):
        """Load display evidence, leaving large discovery/task history in storage."""
        return self._fetch("""
            WITH latest AS (
                SELECT DISTINCT ON (expense_item_id) id,expense_item_id,run_uuid,completed_at,payload
                  FROM enrichment.receipt_collaborations
                 WHERE expense_item_id=ANY(%s)
                 ORDER BY expense_item_id,completed_at DESC,id DESC
            )
            SELECT c.id,c.expense_item_id,c.run_uuid,c.completed_at,
                   jsonb_build_object(
                       'decision', display.payload->'decision',
                       'blocking_errors', display.payload->'blocking_errors',
                       'search_results', COALESCE((
                           SELECT jsonb_agg(jsonb_build_object('id',candidate->'id',
                               'title',candidate->'title','url',candidate->'url',
                               'evidence',candidate->'evidence'))
                           FROM (SELECT candidate FROM jsonb_array_elements(
                               COALESCE(display.payload->'search_results','[]'::jsonb))
                               WITH ORDINALITY AS results(candidate,position)
                               WHERE candidate->>'id'=display.payload->'decision'->>'candidate_id'
                               ORDER BY position LIMIT 1) selected
                       ),'[]'::jsonb),
                       'evidence_bundle', jsonb_build_object('sources', COALESCE((
                           SELECT jsonb_agg(jsonb_build_object(
                               'id',source->'id','kind',source->'kind','text',source->'text',
                               'engine',source->'engine','pass_id',source->'pass_id',
                               'variant',source->'variant','ocr_run_uuid',source->'ocr_run_uuid',
                               'line_number',source->'line_number','page_number',source->'page_number',
                               'evidence_id',source->'evidence_id'))
                           FROM jsonb_array_elements(COALESCE(
                               display.payload->'evidence_bundle'->'sources','[]'::jsonb)) sources(source)
                           WHERE source->>'kind' IN ('ocr_pass','ocr_consensus')
                       ),'[]'::jsonb)),
                       'reading_hypotheses', COALESCE(display.payload->'reading_hypotheses','[]'::jsonb)
                   ) AS payload,a.occurred_at AS accepted_at
              FROM latest c
              -- Expand toasted JSON once per row; OFFSET prevents flattening
              -- this projection into each field/candidate expression.
              CROSS JOIN LATERAL (
                  SELECT c.payload || '{}'::jsonb AS payload OFFSET 0
              ) display
              LEFT JOIN LATERAL (
                  SELECT occurred_at FROM lineage.receipt_events
                   WHERE source_sha256=%s AND payload->>'event'='product_recommendation_accepted'
                     AND payload->>'collaboration_id'=c.id::text
                   ORDER BY occurred_at DESC LIMIT 1
              ) a ON TRUE
             ORDER BY c.expense_item_id
        """, (item_ids, source_sha256))

    def pending_duplicates(self, *, limit: int = 50, offset: int = 0) -> Page:
        sql = """
            SELECT d.id, left_evidence_id, right_evidence_id, canonical_expense_pk,
                   score, disposition, reasons, item_similarity, resolution_status,
                   l.source_reference AS left_source, r.source_reference AS right_source,
                   l.merchant AS left_merchant,r.merchant AS right_merchant,
                   l.total AS left_total,r.total AS right_total,
                   l.expense_pk AS left_expense,r.expense_pk AS right_expense
              FROM budget.receipt_duplicate_links d
              JOIN budget.receipt_evidence l ON l.id=d.left_evidence_id
              JOIN budget.receipt_evidence r ON r.id=d.right_evidence_id
             WHERE resolution_status = 'pending'
               AND COALESCE(l.raw_payload->>'source_archived','false') <> 'true'
               AND COALESCE(r.raw_payload->>'source_archived','false') <> 'true'
             ORDER BY score DESC, d.id
             LIMIT %s OFFSET %s
        """
        return Page(self._fetch(sql, (limit, offset)), limit, offset)

    def transaction_reconciliation(self, *, limit: int = 50, offset: int = 0) -> Page:
        from ..transactions.database import connect
        bank=LedgerQueryService(self._accounting_connect or connect)
        sql = """
            SELECT ft.id AS transaction_id, ft.transaction_date, ft.posting_date,
                   ft.amount, ft.currency, ft.description, ft.payer, ft.payer_source,
                   ft.card_last4, ft.raw_source->>'kind' AS kind,
                   a.nickname AS account_nickname,
                   COALESCE(a.primary_card_last4,(SELECT n.last4 FROM accounting.account_numbers n
                     WHERE n.account_id=a.id AND n.number_kind='bank_account' ORDER BY n.id LIMIT 1)) AS account_last4,
                   (SELECT count(*) FROM accounting.transaction_allocations a WHERE a.transaction_id=ft.id) AS allocation_count,
                   NULL::bigint AS expense_pk,
                   CASE WHEN EXISTS(SELECT 1 FROM accounting.transaction_allocations a WHERE a.transaction_id=ft.id)
                        THEN 'confirmed allocations' ELSE 'unallocated' END AS outcome
              FROM accounting.financial_transactions ft
              LEFT JOIN accounting.accounts a ON a.id=ft.account_id
             ORDER BY ft.transaction_date DESC, ft.id DESC
             LIMIT %s OFFSET %s
        """
        return Page(bank._fetch(sql, (limit, offset)), limit, offset)

    def receipt_processing_status(self, *, limit: int = 100, offset: int = 0,
                                  sort: str = "last_attempted_at", direction: str = "desc",
                                  month: str | None = None) -> Page:
        sort_column = RECEIPT_PROCESSING_SORT_COLUMNS.get(sort, "last_attempted_at")
        sort_direction = "ASC" if direction.lower() == "asc" else "DESC"
        month = processing_month(month)
        params: tuple[Any, ...] = ()
        where = ""
        if month == "unassigned":
            where = "WHERE source_month IS NULL"
        elif month:
            where = "WHERE source_month = %s"
            params = (month,)
        catalogue = f"""WITH processing AS (
            SELECT r.source_sha256, r.source_reference,
                   COALESCE(s.status, CASE WHEN re.evidence_type = 'electronic'
                            THEN 'imported' ELSE 'not_started' END) AS status,
                   COALESCE(s.attempts, 0) AS attempts, s.last_error,
                   s.first_attempted_at, s.last_attempted_at,
                   COALESCE(s.completed_at, CASE WHEN re.evidence_type = 'electronic'
                            THEN re.created_at END) AS completed_at,
                   COALESCE(s.updated_at, r.updated_at) AS updated_at,
                   substring(r.source_reference from
                       '(?:^|/)([0-9]{{4}}-(?:0[1-9]|1[0-2]))(?:-[0-9]{{2}})?/') AS source_month
              FROM {RECEIPT_CATALOGUE} r
              LEFT JOIN ingest.receipt_processing_status s USING (source_sha256)
              LEFT JOIN LATERAL (
                  SELECT evidence_type, created_at
                    FROM budget.receipt_evidence
                   WHERE source_sha256 = r.source_sha256
                   ORDER BY is_primary_source DESC, id LIMIT 1
              ) re ON TRUE
             WHERE NOT r.source_archived
        )"""
        count_rows = self._fetch(f"{catalogue} SELECT COUNT(*) AS total_count FROM processing {where}", params)
        total_count = int(count_rows[0]["total_count"]) if count_rows else 0
        sql = f"""{catalogue}
            SELECT source_sha256, source_reference, status, attempts, last_error,
                   first_attempted_at, last_attempted_at, completed_at, updated_at, source_month
              FROM processing
              {where}
             ORDER BY {sort_column} {sort_direction} NULLS LAST,
                      source_reference ASC, source_sha256 ASC
             LIMIT %s OFFSET %s
        """
        return Page(self._fetch(sql, (*params, limit, offset)), limit, offset, total_count)
