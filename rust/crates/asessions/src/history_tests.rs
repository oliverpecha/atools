use super::{blank_record, history_row, short_row_index, HistoryRecord};

fn row(idx: usize, id: &str) -> HistoryRecord {
    let mut rec = blank_record();
    rec.idx = idx;
    rec.canonical_id = id.to_string();
    rec
}

#[test]
fn one_based_row_index_lookup() {
    assert_eq!(short_row_index(""), None);
    assert_eq!(short_row_index("0"), None);
    assert_eq!(short_row_index("00"), None);
    assert_eq!(short_row_index("1"), Some(1));
    assert_eq!(short_row_index("12"), Some(12));
    assert_eq!(short_row_index("9999"), Some(9999));
    assert_eq!(short_row_index("10000"), None);
    assert_eq!(short_row_index("#1"), None);
    assert_eq!(short_row_index("1a"), None);
    assert_eq!(short_row_index(" 12 "), Some(12));
    assert_eq!(short_row_index(" 0 "), None);

    let records = vec![row(1, "first"), row(2, "second")];
    assert_eq!(history_row(&records, "1").map(|r| r.canonical_id.as_str()), Some("first"));
    assert_eq!(history_row(&records, " 2 ").map(|r| r.canonical_id.as_str()), Some("second"));
    assert!(history_row(&records, "3").is_none());
    assert!(history_row(&records, "0").is_none());

    let zero_based = vec![row(0, "bogus")];
    assert!(history_row(&zero_based, "0").is_none());

    let reversed = vec![row(2, "second"), row(1, "first")];
    assert_eq!(history_row(&reversed, "1").map(|r| r.canonical_id.as_str()), Some("first"));
    assert_eq!(history_row(&reversed, "2").map(|r| r.canonical_id.as_str()), Some("second"));
}
