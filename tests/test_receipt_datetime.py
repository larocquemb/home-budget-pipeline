import unittest

from home_budget_pipeline.receipts.datetime import date_part, extract_transaction_datetime


class ReceiptDatetimeTests(unittest.TestCase):
    def test_terminal_response_codes_are_not_collapsed_year_month_day_dates(self):
        for text in ('05/123 APPROVED', '01/027 APPROVED - THANK YOU', 'REFERENCE 08/221'):
            with self.subTest(text=text):
                self.assertIsNone(extract_transaction_datetime(text))

    def test_year_first_terminal_dates_require_a_real_second_separator(self):
        for text in ('DATE: 26/08/14 13:20', "DATE: 26/08,'14 13:20", 'DATE: 26/08 14 13:20'):
            with self.subTest(text=text):
                self.assertEqual(extract_transaction_datetime(text), '2026-08-14T13:20:00')

    def test_compact_datetime_label_outranks_date_like_barcode_digits(self):
        text='DateTime: 26/08/14 13:20:00\n9912345678920200625123'
        self.assertEqual(extract_transaction_datetime(text), '2026-08-14T13:20:00')

    def test_date_value_before_its_label_keeps_purpose_and_original_row(self):
        from home_budget_pipeline.receipts.datetime import transaction_datetime_evidence
        text='26/08/14 13:20:00\nDATE/TIME:\nREFERENCE 9912345678920200625123'
        candidates=transaction_datetime_evidence(text)
        self.assertEqual(extract_transaction_datetime(text), '2026-08-14T13:20:00')
        self.assertEqual(candidates[0]['purpose_rank'], 2)
        self.assertEqual(candidates[0]['line_number'], 1)
        self.assertEqual(candidates[-1]['purpose_rank'], 3)

    def test_reverse_label_does_not_cross_an_intervening_row(self):
        text='26/08/14 13:20:00\nOTHER TEXT\nDATE/TIME:'
        self.assertIsNone(extract_transaction_datetime(text))

    def test_contest_terms_exclude_damaged_closing_date_across_rows(self):
        text = '08/14/26 13:20\nRules on Contest website. Open to\nresidents of Canada.\nCootest ands Feb 28 2028.\nSkill testing question required.'
        self.assertEqual(extract_transaction_datetime(text), '2026-08-14T13:20:00')
        self.assertIsNone(extract_transaction_datetime(text.split('\n',1)[1]))

    def test_explicit_transaction_date_after_contest_terms_is_still_usable(self):
        text = 'Contest rules on website\nEnds Feb 28 2028\nPurchase date: 08/14/26 13:20'
        self.assertEqual(extract_transaction_datetime(text), '2026-08-14T13:20:00')

    def test_product_decimal_and_signed_parameter_are_not_a_date(self):
        text = '246810 OPTICAL 9.9 -4.60 119.99 N\n07/09/2026 11:25'
        self.assertEqual(extract_transaction_datetime(text), '2026-07-09T11:25:00')
        self.assertIsNone(extract_transaction_datetime('OPTICAL 9.9 -4.60 119.99 N'))
        self.assertIsNone(extract_transaction_datetime('PARAMETER 9-4.60'))

    def test_month_name_with_time(self):
        self.assertEqual(
            extract_transaction_datetime("May 18, 2026 2:32 PM"),
            "2026-05-18T14:32:00",
        )

    def test_month_name_invoice_date(self):
        self.assertEqual(
            extract_transaction_datetime("INVOICE: 3000967594 May 10, 2026"),
            "2026-05-10",
        )

    def test_numeric_mdy_with_time(self):
        self.assertEqual(
            extract_transaction_datetime("07/09/26 11:25:23"),
            "2026-07-09T11:25:23",
        )

    def test_numeric_mdy_tolerates_ocr_spacing_and_punctuation(self):
        variants = (
            "5 / 31 / 26 10 : 07",
            "05-31-2026 10:07",
            "5.31.26 10:07",
            "5/31,’26 10:07",
        )
        for text in variants:
            with self.subTest(text=text):
                self.assertEqual(extract_transaction_datetime(text), "2026-05-31T10:07:00")

    def test_terminal_yymmdd_with_time(self):
        self.assertEqual(
            extract_transaction_datetime("PIES TIME : 26/06/03 17:30:42"),
            "2026-06-03T17:30:42",
        )

    def test_noisy_terminal_yymmdd(self):
        self.assertEqual(
            extract_transaction_datetime("DATE/TIME: 26/05,'31 10:35:11"),
            "2026-05-31T10:35:11",
        )

    def test_rejects_invalid_ocr_date_and_ignores_policy_date(self):
        text = """4171968 SALE RIN 925! 3907 040 6/31,'26 10:07
Effective 11/27/2022 Clearance sales are considered final
6/31/26 10:07"""
        self.assertIsNone(extract_transaction_datetime(text))

    def test_prefers_later_receipt_timestamp_over_effective_policy_date(self):
        text = """SALE £/31/26 10:07
Effective 11/27/2022 Clearance sales are considered final
5/31/26 10:07"""
        self.assertEqual(
            extract_transaction_datetime(text),
            "2026-05-31T10:07:00",
        )

    def test_date_part(self):
        self.assertEqual(date_part("2026-05-18T14:32:00"), "2026-05-18")
        self.assertEqual(date_part("2026-05-18"), "2026-05-18")
        self.assertIsNone(date_part(None))


if __name__ == "__main__":
    unittest.main()


def test_browser_print_timestamp_is_metadata_for_any_merchant():
    for header in ('8/24/27, 9:11 AM Orders & Purchases | ExampleMart',
                   '8/24/27, 9:11 AM\nYour purchase history'):
        text = header + '\n07/09/2027 12:29\nhttps://example.test/ordersandpurchases 1/1'
        assert extract_transaction_datetime(text) == '2027-07-09T12:29:00'
        assert extract_transaction_datetime(header + '\nhttps://example.test/receipt 1/1') is None


def test_unmarked_timestamp_is_retained_without_browser_print_context():
    assert extract_transaction_datetime('8/24/27, 9:11 AM') == '2027-08-24'


def test_unambiguous_day_first_dates_preserve_clock():
    assert extract_transaction_datetime("23-11-2028 09:17:42") == "2028-11-23T09:17:42"
    assert extract_transaction_datetime("23/11/2028 09:17:42") == "2028-11-23T09:17:42"
    assert extract_transaction_datetime("11-23-2028 09:17:42") == "2028-11-23T09:17:42"


def test_ambiguous_hyphenated_date_is_not_silently_month_first():
    from home_budget_pipeline.receipts.datetime import transaction_datetime_evidence, allows_filename_date
    text="PURCHASE 07-04-2028 09:17:42\nRespond by 14/04/28"
    assert extract_transaction_datetime(text) is None
    assert {c["value"] for c in transaction_datetime_evidence(text)} == {"2028-07-04T09:17:42","2028-04-07T09:17:42"}
    assert not allows_filename_date(text)
    assert extract_transaction_datetime("04-04-2028 09:17:42") == "2028-04-04T09:17:42"


def test_ambiguous_order_remains_conflict_across_ocr_engines():
    from home_budget_pipeline.receipts.summary_evidence import resolve
    text="07-04-2028 09:17:42"
    observations=[{"text":text,"engine":engine,"pass_id":i,"status":"success"} for i,engine in enumerate(["tesseract","paddle"])]
    date=resolve(text,observations)["transaction_datetime"]
    assert date["value"] is None and date["status"]=="conflict"
