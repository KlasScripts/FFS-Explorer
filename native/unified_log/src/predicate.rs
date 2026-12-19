//! The pinned positive SQLite predicate (ileapp_important.sql) evaluated in
//! Rust, with SQLite's own rules, so a record needs no SQLite statement
//! (2026-12-19: the statement was about half the decoder's CPU on CTF23).
//!
//! What it copies from SQLite (default build, case_sensitive_like off):
//! - `LIKE`: `%` is any run of characters, `_` one character (not byte);
//!   ASCII letters match either case, every other character only itself;
//!   the value is read up to its first NUL (SQLite's LIKE reads the C
//!   string). There is no ESCAPE in the query.
//! - `=`: the whole value, byte for byte (BINARY), NUL included.
//! - A NULL value (no process, subsystem or category) matches nothing. The
//!   query has only AND / OR, so a NULL operand can never make it true and
//!   treating it as false gives SQLite's answer.
//!
//! `compile` returns None for anything else in the query, and the caller
//! then keeps SQLite. `important-exact` always uses SQLite (the reference),
//! and FFS_UL_CHECK_PREDICATE=1 runs both on every record and counts any
//! disagreement (main.rs).

use aho_corasick::{AhoCorasick, AhoCorasickBuilder, MatchKind};

#[derive(Clone, Copy, Debug)]
enum Column {
    Message = 0,
    Process,
    Subsystem,
    Category,
}

#[derive(Clone, Debug, PartialEq)]
enum Piece {
    Any,
    One,
    Char(char),
}

#[derive(Debug)]
enum Node {
    Or(Vec<Node>),
    And(Vec<Node>),
    /// event_message LIKE '%literal%' with no wildcard inside: found by one
    /// automaton pass over the message (index into its patterns)
    Contains(usize),
    Like(Column, Vec<Piece>),
    Equals(Column, String),
}

pub struct Predicate {
    root: Node,
    contains: AhoCorasick,
    n_contains: usize,
}

impl Predicate {
    pub fn compile(query: &str) -> Option<Self> {
        let (_, expression) = query.split_once("WHERE ")?;
        let lexer = regex::Regex::new(
            r"\s+|--[^\n]*|/\*(?s:.*?)\*/|'(?:''|[^'])*'|[A-Za-z_][A-Za-z_0-9]*|[=()]",
        ).ok()?;
        let mut end = 0;
        let mut tokens = Vec::new();
        for token in lexer.find_iter(expression) {
            if token.start() != end {
                return None;
            }
            end = token.end();
            let token = token.as_str();
            if !(token.trim().is_empty() || token.starts_with("--") || token.starts_with("/*")) {
                tokens.push(token);
            }
        }
        if end != expression.len() {
            return None;
        }
        let mut literals = Vec::new();
        let mut cursor = 0;
        let root = alternatives(&tokens, &mut cursor, &mut literals)?;
        if cursor != tokens.len() {
            return None;
        }
        // ASCII-only case folding on bytes is SQLite's rule on UTF-8 text: a
        // non-ASCII byte only matches itself, and a valid UTF-8 needle found in
        // valid UTF-8 text always starts and ends on character boundaries.
        let contains = AhoCorasickBuilder::new()
            .ascii_case_insensitive(true)
            .match_kind(MatchKind::Standard)
            .build(&literals)
            .ok()?;
        Some(Self { root, contains, n_contains: literals.len() })
    }

    pub fn matches(&self, message: &str, process: Option<&str>, subsystem: Option<&str>,
                   category: Option<&str>) -> bool {
        let values = [Some(message), process, subsystem, category];
        let mut found = vec![false; self.n_contains];
        let text = before_nul(message);
        for hit in self.contains.find_overlapping_iter(text.as_bytes()) {
            found[hit.pattern().as_usize()] = true;
        }
        eval(&self.root, &values, &found)
    }
}

fn eval(node: &Node, values: &[Option<&str>; 4], found: &[bool]) -> bool {
    match node {
        Node::Or(nodes) => nodes.iter().any(|n| eval(n, values, found)),
        Node::And(nodes) => nodes.iter().all(|n| eval(n, values, found)),
        Node::Contains(index) => found[*index],
        Node::Like(column, pattern) => values[*column as usize]
            .is_some_and(|value| like(pattern, before_nul(value))),
        Node::Equals(column, literal) => values[*column as usize] == Some(literal.as_str()),
    }
}

fn before_nul(value: &str) -> &str {
    value.split('\0').next().unwrap_or("")
}

fn same(a: char, b: char) -> bool {
    a == b || (a.is_ascii() && b.is_ascii() && a.eq_ignore_ascii_case(&b))
}

/// SQLite LIKE without ESCAPE: `%` any run, `_` one character.
fn like(pattern: &[Piece], value: &str) -> bool {
    let text: Vec<char> = value.chars().collect();
    let (mut p, mut s) = (0, 0);
    let mut star: Option<(usize, usize)> = None;
    while s < text.len() {
        match pattern.get(p) {
            Some(Piece::Any) => {
                star = Some((p, s));
                p += 1;
                continue;
            }
            Some(Piece::One) => {
                p += 1;
                s += 1;
                continue;
            }
            Some(Piece::Char(c)) if same(*c, text[s]) => {
                p += 1;
                s += 1;
                continue;
            }
            _ => {}
        }
        match star {
            Some((star_p, star_s)) => {
                star = Some((star_p, star_s + 1));
                p = star_p + 1;
                s = star_s + 1;
            }
            None => return false,
        }
    }
    pattern[p..].iter().all(|piece| *piece == Piece::Any)
}

fn alternatives(tokens: &[&str], cursor: &mut usize, literals: &mut Vec<String>) -> Option<Node> {
    let mut nodes = vec![conjunction(tokens, cursor, literals)?];
    while tokens.get(*cursor) == Some(&"OR") {
        *cursor += 1;
        nodes.push(conjunction(tokens, cursor, literals)?);
    }
    Some(if nodes.len() == 1 { nodes.pop()? } else { Node::Or(nodes) })
}

fn conjunction(tokens: &[&str], cursor: &mut usize, literals: &mut Vec<String>) -> Option<Node> {
    let mut nodes = vec![atom(tokens, cursor, literals)?];
    while tokens.get(*cursor) == Some(&"AND") {
        *cursor += 1;
        nodes.push(atom(tokens, cursor, literals)?);
    }
    Some(if nodes.len() == 1 { nodes.pop()? } else { Node::And(nodes) })
}

fn atom(tokens: &[&str], cursor: &mut usize, literals: &mut Vec<String>) -> Option<Node> {
    if tokens.get(*cursor) == Some(&"(") {
        *cursor += 1;
        let inner = alternatives(tokens, cursor, literals)?;
        if tokens.get(*cursor) != Some(&")") {
            return None;
        }
        *cursor += 1;
        return Some(inner);
    }
    let column = match *tokens.get(*cursor)? {
        "event_message" => Column::Message,
        "process_image_path" => Column::Process,
        "subsystem" => Column::Subsystem,
        "category" => Column::Category,
        _ => return None,
    };
    let operator = *tokens.get(*cursor + 1)?;
    let literal = tokens.get(*cursor + 2)?.strip_prefix('\'')?.strip_suffix('\'')?
        .replace("''", "'");
    *cursor += 3;
    match operator {
        "=" => Some(Node::Equals(column, literal)),
        "LIKE" => {
            if literal.contains('\0') {
                return None;
            }
            let pattern: Vec<Piece> = literal.chars().map(|c| match c {
                '%' => Piece::Any,
                '_' => Piece::One,
                c => Piece::Char(c),
            }).collect();
            let inner = literal.strip_prefix('%').and_then(|l| l.strip_suffix('%'));
            match (column, inner) {
                (Column::Message, Some(inner)) if !inner.is_empty()
                    && !inner.contains(['%', '_']) => {
                    literals.push(inner.to_string());
                    Some(Node::Contains(literals.len() - 1))
                }
                _ => Some(Node::Like(column, pattern)),
            }
        }
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::{Connection, params};

    fn pieces(pattern: &str) -> Vec<Piece> {
        pattern.chars().map(|c| match c {
            '%' => Piece::Any,
            '_' => Piece::One,
            c => Piece::Char(c),
        }).collect()
    }

    fn sqlite_like(db: &Connection, value: &str, pattern: &str) -> bool {
        db.query_row("SELECT ?1 LIKE ?2", params![value, pattern], |row| row.get(0)).unwrap()
    }

    #[test]
    fn like_agrees_with_sqlite_on_awkward_text() {
        let db = Connection::open_in_memory().unwrap();
        let values = ["", "a", "A", "abc", "ABC", "aXc", "a\u{e9}c", "a\u{c9}c", "\u{e9}", "\u{c9}",
                      "UILocked: yes", "uilocked:", "contact 1 presence: x", "contact \u{e9} presence:",
                      "contact  presence:", "x\0UILocked:", "UILocked:\0tail", "%_", "a%b", "ﬀ", "ß",
                      "com.apple.navigation.VirtualGarage", "Kelvin K", "\u{212a}elvin", "aaa", "ab"];
        let patterns = ["%", "_", "a", "A%", "%c", "a_c", "%b%", "UILocked:%", "%contact _ presence:%",
                        "com.apple.Navigation%", "\u{e9}", "%\u{e9}%", "_%_", "%%a", "a%", "%a%a%",
                        "kelvin%", "%_presence:%", "ß", "%ss%", "%ab", "a%b", "%a_"];
        for value in values {
            for pattern in patterns {
                assert_eq!(like(&pieces(pattern), before_nul(value)), sqlite_like(&db, value, pattern),
                           "{value:?} LIKE {pattern:?}");
            }
        }
    }

    #[test]
    fn like_agrees_with_sqlite_on_random_text() {
        let db = Connection::open_in_memory().unwrap();
        let alphabet = ['a', 'B', 'b', '%', '_', '\u{e9}', '\u{c9}', ' ', ':', 'z', '\0'];
        let mut state = 0x2545_f491_4f6c_dd1du64;
        let mut next = |n: usize| {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            (state % n as u64) as usize
        };
        for _ in 0..20_000 {
            let value: String = (0..next(9)).map(|_| alphabet[next(alphabet.len())]).collect();
            let pattern: String = (0..next(7)).map(|_| alphabet[next(alphabet.len() - 1)]).collect();
            assert_eq!(like(&pieces(&pattern), before_nul(&value)), sqlite_like(&db, &value, &pattern),
                       "{value:?} LIKE {pattern:?}");
        }
    }

    #[test]
    fn the_pinned_query_compiles_and_agrees_with_sqlite() {
        let query = include_str!("ileapp_important.sql");
        let predicate = Predicate::compile(query).expect("the pinned predicate compiles");
        let db = Connection::open_in_memory().unwrap();
        let mut stmt = db.prepare(crate::IMPORTANT_QUERY).unwrap();
        let cases: [(&str, Option<&str>, Option<&str>, Option<&str>); 12] = [
            ("Take screenshot", None, None, None),
            ("take SCREENSHOT now", Some(""), Some(""), Some("")),
            ("Unrelated message", None, Some("com.apple.sharing"), Some("AirDrop")),
            ("Unrelated message", None, Some("different.subsystem"), Some("AirDrop")),
            ("x\0Take screenshot", None, None, None),
            ("UILocked: 1", None, Some("com.apple.springboard"), None),
            ("UILocked: 1", None, Some("com.apple.SpringBoardX"), None),
            ("anything", None, Some("com.apple.navigation.VirtualGarage"), None),
            ("anything", None, None, Some("call")),
            ("anything", None, None, Some("CALL")),
            ("anything", None, None, Some("call\0")),
            ("contact \u{e9} presence: away", None, None, None),
        ];
        for (message, process, subsystem, category) in cases {
            let expected: bool = stmt.query_row(params![message, process, subsystem, category],
                                                |row| row.get(0)).unwrap();
            assert_eq!(predicate.matches(message, process, subsystem, category), expected,
                       "{message:?} {process:?} {subsystem:?} {category:?}");
        }
    }
}
