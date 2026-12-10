//! Inline Ratcliff/Obershelp `SequenceMatcher.ratio` and `get_close_matches`.

use std::collections::HashMap;

fn index_b(b: &[char]) -> HashMap<char, Vec<usize>> {
    let mut map: HashMap<char, Vec<usize>> = HashMap::new();
    for (j, ch) in b.iter().copied().enumerate() {
        map.entry(ch).or_default().push(j);
    }
    map
}

fn longest_match(a: &[char], index: &HashMap<char, Vec<usize>>, alo: usize, ahi: usize, blo: usize, bhi: usize) -> (usize, usize, usize) {
    let mut best_i = alo;
    let mut best_j = blo;
    let mut best = 0usize;
    let mut j2len: HashMap<usize, usize> = HashMap::new();
    for (i, ch) in a.iter().enumerate().take(ahi).skip(alo) {
        let mut next: HashMap<usize, usize> = HashMap::new();
        if let Some(js) = index.get(ch) {
            for &j in js {
                if j < blo {
                    continue;
                }
                if j >= bhi {
                    break;
                }
                let prev = if j == 0 { 0 } else { j2len.get(&(j - 1)).copied().unwrap_or(0) };
                let k = prev + 1;
                next.insert(j, k);
                if k > best {
                    best = k;
                    best_i = i + 1 - k;
                    best_j = j + 1 - k;
                }
            }
        }
        j2len = next;
    }
    (best_i, best_j, best)
}

fn matching_size(a: &[char], b: &[char]) -> usize {
    if a.is_empty() || b.is_empty() {
        return 0;
    }
    let index = index_b(b);
    fn rec(a: &[char], index: &HashMap<char, Vec<usize>>, alo: usize, ahi: usize, blo: usize, bhi: usize) -> usize {
        let (i, j, k) = longest_match(a, index, alo, ahi, blo, bhi);
        if k == 0 {
            return 0;
        }
        let left = rec(a, index, alo, i, blo, j);
        let right = rec(a, index, i + k, ahi, j + k, bhi);
        k + left + right
    }
    rec(a, &index, 0, a.len(), 0, b.len())
}

pub fn ratio(a: &str, b: &str) -> f64 {
    if a.is_empty() && b.is_empty() {
        return 1.0;
    }
    let ac: Vec<char> = a.chars().collect();
    let bc: Vec<char> = b.chars().collect();
    let denom = ac.len() + bc.len();
    if denom == 0 {
        return 1.0;
    }
    2.0 * matching_size(&ac, &bc) as f64 / denom as f64
}

pub fn get_close_matches<'a>(word: &str, possibilities: &'a [String], n: usize, cutoff: f64) -> Vec<&'a str> {
    let mut scored: Vec<(f64, usize, &str)> = Vec::new();
    for (idx, cand) in possibilities.iter().enumerate() {
        let score = ratio(cand, word);
        if score >= cutoff {
            scored.push((score, idx, cand.as_str()));
        }
    }
    scored.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal).then(a.1.cmp(&b.1)));
    scored.into_iter().take(n).map(|(_, _, s)| s).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ratios_match_difflib() {
        let check = |a: &str, b: &str, expect: f64| {
            let got = ratio(a, b);
            assert!((got - expect).abs() < 1e-6, "{a} {b} got {got} expect {expect}");
        };
        check("gpt-5", "gpt-4o", 0.727273);
        check("claude-opus", "claude-opus-5", 0.916667);
        check("gemini", "gemini-2.5-flash", 0.545455);
        check("auto", "composer-2.5", 0.125);
        check("mistral", "mistral-large-4", 0.636364);
        let pool = vec![
            "goose:gemini-3.8-flash".into(),
            "nvidia:mistral".into(),
            "cursor-grok".into(),
            "gpt-4o".into(),
        ];
        let close = get_close_matches("gemini", &pool, 5, 0.35);
        assert_eq!(close, vec!["goose:gemini-3.8-flash"]);
        assert!(get_close_matches("zzzz", &["alpha".into(), "beta".into()], 5, 0.35).is_empty());
    }
}
