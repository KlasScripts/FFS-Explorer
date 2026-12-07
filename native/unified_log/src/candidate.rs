//! Necessary literal checks for the pinned positive SQLite predicate.

use regex::bytes::Regex;

#[derive(Clone, Copy)]
enum Column {
    Message = 0,
    Process,
    Subsystem,
    Category,
}

struct Anchor {
    column: Column,
    pattern: String,
    weight: usize,
}

pub struct Candidate {
    columns: [Option<Regex>; 4],
}

impl Candidate {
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

        let mut cursor = 0;
        let anchors = alternatives(&tokens, &mut cursor)?;
        if cursor != tokens.len() {
            return None;
        }

        let mut patterns: [Vec<String>; 4] = Default::default();
        for anchor in anchors {
            patterns[anchor.column as usize].push(anchor.pattern);
        }
        let mut columns: [Option<Regex>; 4] = Default::default();
        for (column, mut patterns) in columns.iter_mut().zip(patterns) {
            if !patterns.is_empty() {
                patterns.sort_unstable();
                patterns.dedup();
                *column = Some(Regex::new(&patterns.join("|")).ok()?);
            }
        }
        Some(Self { columns })
    }

    pub fn matches(&self, message: &str, process: Option<&str>, subsystem: Option<&str>,
                   category: Option<&str>) -> bool {
        self.columns.iter().zip([Some(message), process, subsystem, category])
            .any(|(pattern, value)| match (pattern, value) {
                (Some(pattern), Some(value)) => pattern.is_match(value.as_bytes()),
                _ => false,
            })
    }
}

fn alternatives(tokens: &[&str], cursor: &mut usize) -> Option<Vec<Anchor>> {
    let mut result = conjunction(tokens, cursor)?;
    while tokens.get(*cursor) == Some(&"OR") {
        *cursor += 1;
        result.extend(conjunction(tokens, cursor)?);
    }
    Some(result)
}

fn conjunction(tokens: &[&str], cursor: &mut usize) -> Option<Vec<Anchor>> {
    let mut result = atom(tokens, cursor)?;
    while tokens.get(*cursor) == Some(&"AND") {
        *cursor += 1;
        let next = atom(tokens, cursor)?;
        // Either operand is necessary. Prefer the one with more specific literals.
        let weight = |group: &[Anchor]| group.iter().map(|a| a.weight).min().unwrap_or(0);
        if weight(&next) > weight(&result) {
            result = next;
        }
    }
    Some(result)
}

fn atom(tokens: &[&str], cursor: &mut usize) -> Option<Vec<Anchor>> {
    if tokens.get(*cursor) == Some(&"(") {
        *cursor += 1;
        let inner = alternatives(tokens, cursor)?;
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
    let (pattern, weight) = match operator {
        "=" => (format!(r"\A{}\z", regex::escape(&literal)), literal.len() + 4),
        "LIKE" => {
            let anchor = literal.split(['%', '_']).max_by_key(|part| part.len())?;
            if anchor.is_empty() || !anchor.is_ascii() {
                return None;
            }
            (format!("(?i-u:{})", regex::escape(anchor)), anchor.len())
        }
        _ => return None,
    };
    Some(vec![Anchor { column, pattern, weight }])
}
