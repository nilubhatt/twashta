from twashta.dates import Confidence, resolve


def fixed_extractor(date, conf="HIGH", note="header"):
    def extract(raw_text, doc_type):
        return date, conf, note
    return extract


def none_extractor(raw_text, doc_type):
    return None, "LOW", ""


def test_transcript_orders_by_content_date():
    r = resolve(
        doc_type="meeting_transcript",
        raw_text="Meeting — June 10, 2026 ...",
        embedded_created=None,
        drive_created="2026-06-15",
        bulk_import=False,
        extract_content_date=fixed_extractor("2026-06-10"),
    )
    assert r.processing_order_date == "2026-06-10"
    assert r.processing_order_source == "content_extracted"
    assert r.document_event_date == "2026-06-10"
    assert r.processing_order_confidence is Confidence.HIGH


def test_non_transcript_orders_by_file_metadata_not_content():
    # The stated requirement: other files order by created metadata even when
    # a content date exists — the content date feeds document_event_date.
    r = resolve(
        doc_type="slide_deck",
        raw_text="February 2026 review",
        embedded_created="2026-03-04",
        drive_created="2026-06-15",
        bulk_import=False,
        extract_content_date=fixed_extractor("2026-02-18"),
    )
    assert r.processing_order_date == "2026-03-04"
    assert r.processing_order_source == "file_metadata"
    assert r.document_event_date == "2026-02-18"
    assert r.document_event_source == "content_extracted"


def test_bulk_import_caps_drive_created_confidence():
    r = resolve(
        doc_type="doc",
        raw_text="",
        embedded_created=None,
        drive_created="2026-06-15",
        bulk_import=True,
        extract_content_date=none_extractor,
    )
    assert r.processing_order_confidence is Confidence.LOW
    r2 = resolve(
        doc_type="doc", raw_text="", embedded_created=None,
        drive_created="2026-06-15", bulk_import=False,
        extract_content_date=none_extractor,
    )
    assert r2.processing_order_confidence is Confidence.MEDIUM


def test_no_dates_anywhere_falls_back_to_today_low():
    r = resolve(
        doc_type="meeting_transcript",
        raw_text="",
        embedded_created=None,
        drive_created=None,
        bulk_import=False,
        extract_content_date=none_extractor,
        today="2026-06-12",
    )
    assert r.processing_order_date == "2026-06-12"
    assert r.processing_order_confidence is Confidence.LOW
    assert r.document_event_confidence is Confidence.LOW


def test_invalid_extracted_date_is_rejected():
    r = resolve(
        doc_type="meeting_transcript",
        raw_text="",
        embedded_created=None,
        drive_created="2026-06-15",
        bulk_import=False,
        extract_content_date=fixed_extractor("not-a-date"),
    )
    assert r.processing_order_date == "2026-06-15"
    assert r.processing_order_source == "drive_created_time"


def test_confidence_ordering():
    assert Confidence.HIGH >= Confidence.MEDIUM >= Confidence.LOW
    assert not Confidence.LOW >= Confidence.MEDIUM
