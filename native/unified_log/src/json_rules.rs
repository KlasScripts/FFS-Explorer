use macos_unifiedlogs::chunks::firehose::item::{RawItemKind, RawItemValue, parse_items_data};
use macos_unifiedlogs::log_entry::{EventType, ItemsData, LogEntry};
use regex::bytes::RegexSet;
use serde::Deserialize;
use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Step {
    EventType(Option<String>),
    Severity(Option<String>),
    Process(Option<String>),
    Subsystem(Option<String>),
    Category(Option<String>),
    StateDumpTitle(Option<String>),
    Template(Option<String>),
    Argument(Option<Argument>),
    RenderedMessage(Option<Message>),
    Stage(Option<String>),
    Label(Option<String>),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Argument {
    index: usize,
    values: BTreeMap<String, String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Message {
    ContainsAscii(String),
    StartsWith(String),
    StartsWithAscii(String),
    EqualsAscii(String),
}

impl Step {
    fn order(&self) -> u8 {
        match self {
            Self::EventType(_) => 0,
            Self::Severity(_) => 1,
            Self::Process(_) => 2,
            Self::Subsystem(_) => 3,
            Self::Category(_) => 4,
            Self::StateDumpTitle(_) => 5,
            Self::Template(_) => 6,
            Self::Argument(_) => 7,
            Self::RenderedMessage(_) => 8,
            Self::Stage(_) => 9,
            Self::Label(_) => 10,
        }
    }
}

#[derive(Default)]
struct Rule {
    event_type: Option<String>,
    severity: Option<String>,
    process: Option<String>,
    subsystem: Option<String>,
    category: Option<String>,
    title: Option<String>,
    template: Option<String>,
    argument: Option<Argument>,
    message: Option<Message>,
    label: Option<String>,
    stage: Option<String>,
    template_seen: AtomicBool,
    unresolved_templates: AtomicUsize,
}

pub struct Rules {
    entries: Vec<Rule>,
    literal_set: Option<RegexSet>,
    literal_rules: Vec<usize>,
    other_rules: Vec<usize>,
}

#[derive(Debug, PartialEq, Eq)]
pub struct RuleMatch<'a> {
    pub label: &'a str,
    pub stage: Option<&'a str>,
}

impl Rules {
    pub fn compile_all(files: &[&str]) -> Result<Self, Box<dyn std::error::Error>> {
        let mut rules = Vec::new();
        for json in files {
            rules.extend(serde_json::from_str::<Vec<serde_json::Value>>(json)?);
        }
        Self::compile(&serde_json::to_string(&rules)?)
    }

    pub fn compile(json: &str) -> Result<Self, Box<dyn std::error::Error>> {
        let mut entries = Vec::new();
        let mut literals = Vec::new();
        let mut literal_rules = Vec::new();
        let mut other_rules = Vec::new();
        for steps in serde_json::from_str::<Vec<Vec<Step>>>(json)? {
            if steps.windows(2).any(|pair| pair[0].order() >= pair[1].order()) {
                return Err("Unified Log rule checks must appear once and in order".into());
            }
            let mut rule = Rule::default();
            for step in steps {
                match step {
                    Step::EventType(value) => rule.event_type = value,
                    Step::Severity(value) => rule.severity = value,
                    Step::Process(value) => rule.process = value,
                    Step::Subsystem(value) => rule.subsystem = value,
                    Step::Category(value) => rule.category = value,
                    Step::StateDumpTitle(value) => rule.title = value,
                    Step::Template(value) => rule.template = value,
                    Step::Argument(value) => rule.argument = value,
                    Step::RenderedMessage(value) => rule.message = value,
                    Step::Stage(value) => rule.stage = value,
                    Step::Label(value) => rule.label = value,
                }
            }
            if let Some(argument) = &rule.argument {
                if rule.event_type.as_deref() != Some("log")
                    || argument.index != 0
                    || single_string_template(rule.template.as_deref().unwrap_or_default()).is_none()
                    || argument.values.is_empty()
                {
                    return Err("Argument rules currently require a log template with one %s and index 0".into());
                }
            }
            if rule.label.is_none() && rule.argument.is_none() {
                return Err("A Unified Log rule needs an event label".into());
            }
            if let Some(Message::ContainsAscii(text)) = &rule.message {
                if text.is_empty() {
                    return Err("Unified Log text search cannot be empty".into());
                }
                if rule.event_type.is_none() && rule.severity.is_none() && rule.process.is_none()
                    && rule.subsystem.is_none() && rule.category.is_none() && rule.title.is_none()
                    && rule.template.is_none() && rule.argument.is_none()
                {
                    literals.push(format!("(?i-u:{})", regex::escape(text)));
                    literal_rules.push(entries.len());
                }
            }
            if literal_rules.last() != Some(&entries.len()) {
                other_rules.push(entries.len());
            }
            entries.push(rule);
        }
        if entries.is_empty() {
            return Err("No Unified Log rules supplied".into());
        }
        let literal_set = (!literals.is_empty()).then(|| RegexSet::new(literals)).transpose()?;
        Ok(Self { entries, literal_set, literal_rules, other_rules })
    }

    pub fn matches<'a>(&'a self, entry: &LogEntry<'_, '_>, exact: bool) -> Vec<RuleMatch<'a>> {
        if exact {
            entry.message();
            return self.entries.iter().filter_map(|rule| rule.match_record(entry, true)).collect();
        }
        let mut matches: Vec<_> = self.other_rules.iter().filter_map(|&index| {
            self.entries[index].match_record(entry, false).map(|result| (index, result))
        }).collect();
        if let Some(patterns) = &self.literal_set {
            let message = entry.message();
            for pattern in patterns.matches(before_nul(&message).as_bytes()).iter() {
                let index = self.literal_rules[pattern];
                let rule = &self.entries[index];
                if let Some(label) = rule.label.as_deref() {
                    matches.push((index, RuleMatch { label, stage: rule.stage.as_deref() }));
                }
            }
        }
        matches.sort_by_key(|(index, _)| *index);
        matches.into_iter().map(|(_, result)| result).collect()
    }

    pub fn report_template_coverage(&self) {
        for (index, rule) in self.entries.iter().enumerate() {
            if rule.template.is_none() {
                continue;
            }
            let unresolved = rule.unresolved_templates.load(Ordering::Relaxed);
            if unresolved > 0 {
                eprintln!("Unified Log rule {}: {unresolved} candidate records had unresolved template references", index + 1);
            }
            if !rule.template_seen.load(Ordering::Relaxed) {
                eprintln!("Unified Log rule {}: expected template was not verified in candidate records", index + 1);
            }
        }
    }
}

impl Rule {
    fn match_record<'a>(&'a self, entry: &LogEntry<'_, '_>, exact: bool) -> Option<RuleMatch<'a>> {
        let kind = match entry.event_type {
            EventType::Log => "log",
            EventType::Activity => "activity",
            EventType::Trace => "trace",
            EventType::Signpost => "signpost",
            EventType::Statedump => "statedump",
            EventType::Simpledump => "simpledump",
            EventType::Loss => "loss",
            _ => "unknown",
        };
        if !matches_field(&self.event_type, Some(kind))
            || !matches_field(&self.process, entry.process)
            || !matches_field(&self.subsystem, entry.subsystem)
            || !matches_field(&self.category, entry.category)
        {
            return None;
        }
        if let Some(severity) = &self.severity {
            if !severity.eq_ignore_ascii_case(&format!("{:?}", entry.log_type)) {
                return None;
            }
        }
        if let Some(expected) = &self.title {
            if !matches!(entry.items(), ItemsData::Statedump { title_name, .. } if title_name == expected) {
                return None;
            }
        }

        if let Some(expected) = &self.template {
            let Some(resolved) = entry.format_string else {
                self.unresolved_templates.fetch_add(1, Ordering::Relaxed);
                return None;
            };
            if resolved != expected {
                return None;
            }
            self.template_seen.store(true, Ordering::Relaxed);
        }
        let argument_label = if let Some(argument) = &self.argument {
            if !exact {
                if let Some(value) = public_string_argument(entry) {
                    Some(argument.values.get(value)?.as_str())
                } else {
                    Some(rendered_argument_label(entry, argument, self.template.as_deref()?)?)
                }
            } else {
                Some(rendered_argument_label(entry, argument, self.template.as_deref()?)?)
            }
        } else {
            None
        };
        if let Some(check) = &self.message {
            let message = entry.message();
            let text = before_nul(&message);
            let selected = match check {
                Message::ContainsAscii(needle) => text.as_bytes().windows(needle.len().max(1))
                    .any(|part| part.eq_ignore_ascii_case(needle.as_bytes())),
                Message::StartsWith(prefix) => text.starts_with(prefix),
                Message::StartsWithAscii(prefix) => text.as_bytes().get(..prefix.len())
                    .is_some_and(|value| value.eq_ignore_ascii_case(prefix.as_bytes())),
                Message::EqualsAscii(expected) => message.eq_ignore_ascii_case(expected),
            };
            if !selected {
                return None;
            }
        }
        Some(RuleMatch {
            label: argument_label.or(self.label.as_deref())?,
            stage: self.stage.as_deref(),
        })
    }
}

fn before_nul(value: &str) -> &str {
    value.split_once('\0').map_or(value, |(head, _)| head)
}

fn matches_field(expected: &Option<String>, value: Option<&str>) -> bool {
    expected.as_deref().is_none_or(|expected| value == Some(expected))
}

fn single_string_template(template: &str) -> Option<(&str, &str)> {
    let (prefix, suffix) = template.split_once("%s")?;
    (!prefix.contains('%') && !suffix.contains('%')).then_some((prefix, suffix))
}

fn public_string_argument<'a>(entry: &'a LogEntry<'_, '_>) -> Option<&'a str> {
    let ItemsData::Regular { data, flags, private_data_context: None, .. } = entry.items() else {
        return None;
    };
    let (_, decoded) = parse_items_data(data, *flags).ok()?;
    if decoded.backtrace_data.is_some() || decoded.items.len() != 1 {
        return None;
    }
    match &decoded.items[0] {
        item if item.item_type == RawItemKind::String => match item.value {
            RawItemValue::Str(value) => Some(value),
            _ => None,
        },
        _ => None,
    }
}

fn rendered_argument_label<'a>(entry: &LogEntry<'_, '_>, argument: &'a Argument, template: &str)
    -> Option<&'a str> {
    let (prefix, suffix) = single_string_template(template)?;
    let message = entry.message();
    let message = if let Some(backtrace) = message.strip_prefix("Backtrace:\n") {
        backtrace.split_once("\n\n")?.1
    } else {
        message.as_str()
    };
    let value = message.strip_prefix(prefix)?.strip_suffix(suffix)?;
    argument.values.get(value).map(String::as_str)
}

#[cfg(test)]
mod tests {
    use super::*;
    use macos_unifiedlogs::chunks::firehose::flags::FirehoseFlags;
    use macos_unifiedlogs::log_entry::LogType;
    use std::cell::RefCell;

    pub(super) fn record<'a>(template: &'a str, items: ItemsData<'a>) -> LogEntry<'a, 'a> {
        LogEntry {
            subsystem: Some("com.apple.sharing"),
            category: Some("AirDrop"),
            thread_id: 1,
            pid: 1,
            euid: 0,
            persona_id: None,
            library: None,
            library_uuid: Default::default(),
            activity_id: 0,
            parent_activity_id: None,
            time: 0.0,
            event_type: EventType::Log,
            log_type: LogType::Default,
            process: Some("/usr/libexec/sharingd"),
            process_uuid: Default::default(),
            format_string: Some(template),
            boot_uuid: Default::default(),
            timezone_name: "",
            evidence: Default::default(),
            message_flags: vec![],
            items,
            signpost_id: 0,
            signpost_name: 0,
            resolved_message: RefCell::new(None),
            format_string_error: None,
        }
    }

    fn labels<'a>(rules: &'a Rules, entry: &LogEntry<'_, '_>, exact: bool) -> Vec<&'a str> {
        rules.matches(entry, exact).into_iter().map(|result| result.label).collect()
    }

    #[test]
    fn shared_template_checks_actual_argument_before_rendering() {
        let rules = Rules::compile(r#"[[
            {"event_type":"log"},
            {"process":"/usr/libexec/sharingd"},
            {"template":"Received request: %s"},
            {"argument":{"index":0,"values":{"AirDrop":"AirDrop request received"}}}
        ]]"#).unwrap();
        for (value, expected) in [
            ("AirDrop", vec!["AirDrop request received"]),
            ("Bluetooth", vec![]),
        ] {
            let mut raw = vec![0, 1, 0x20, 4, 0, 0];
            raw.extend_from_slice(&((value.len() + 1) as u16).to_le_bytes());
            raw.extend_from_slice(value.as_bytes());
            raw.push(0);
            let entry = record("Received request: %s", ItemsData::Regular {
                data: &raw,
                flags: FirehoseFlags::empty(),
                is_oversize: false,
                private_data_context: None,
            });
            assert_eq!(public_string_argument(&entry), Some(value));
            assert_eq!(labels(&rules, &entry, false), expected);
            assert!(entry.resolved_message.borrow().is_none());
            assert_eq!(labels(&rules, &entry, true), expected);
        }
    }

    #[test]
    fn one_message_can_match_multiple_text_labels() {
        let rules = Rules::compile(r#"[
            [{"rendered_message":{"contains_ascii":"AirDrop"}},{"label":"AirDrop"}],
            [{"rendered_message":{"contains_ascii":"request"}},{"label":"Request"}]
        ]"#).unwrap();
        let entry = record("aIrDrOp request", ItemsData::None);
        assert_eq!(labels(&rules, &entry, false), ["AirDrop", "Request"]);
        assert_eq!(labels(&rules, &entry, false), labels(&rules, &entry, true));
    }

    #[test]
    fn missing_template_is_recorded_as_unresolved() {
        let rules = Rules::compile(r#"[[
            {"template":"Expected template"},{"label":"Expected event"}
        ]]"#).unwrap();
        let mut entry = record("Other template", ItemsData::None);
        entry.format_string = None;
        assert!(labels(&rules, &entry, false).is_empty());
        assert_eq!(rules.entries[0].unresolved_templates.load(Ordering::Relaxed), 1);
    }
}

// The first record of a capture can be a completion. It must be selected
// even when neither the initiation rule nor any legacy text rule matches.
#[cfg(test)]
mod lifecycle_tests {
    use super::*;
    use super::tests::record;

    #[test]
    fn lifecycle_rules_are_independent_and_share_matching_records() {
        let rules = Rules::compile(include_str!("../rules/airdrop.json")).unwrap();
        for (message, stages, labels) in [
            ("AirDrop server transaction end (0)", vec!["completed"], 1),
            ("AirDrop server transaction end (1)", vec![], 0),
            ("AirDrop server transaction end (0)\0failure", vec![], 0),
            ("startSending a test item", vec!["initiated"], 2),
            ("Opening URLs: test", vec!["received_item_opened"], 1),
        ] {
            let entry = record(message, ItemsData::None);
            let fast = rules.matches(&entry, false);
            assert_eq!(fast, rules.matches(&entry, true));
            assert_eq!(fast.iter().filter_map(|result| result.stage).collect::<Vec<_>>(), stages);
            assert_eq!(fast.len(), labels);
        }
    }

    #[test]
    fn shared_rules_label_app_launch_lines_for_their_report() {
        let rules = Rules::compile_all(&crate::SHARED_RULES).unwrap();
        let labels = |subsystem, message| {
            let mut entry = record(message, ItemsData::None);
            entry.subsystem = Some(subsystem);
            rules.matches(&entry, false).into_iter().map(|result| result.label).collect::<Vec<_>>()
        };
        assert_eq!(
            labels("com.apple.UserNotificationsKit", "Notification cell tap performing default action for request 7A80-83A8"),
            ["App launches: Notification cell tap performing default action"],
        );
        assert_eq!(
            labels("com.apple.UserNotifications", "[com.apple.mobileslideshow] Launch application in foreground for notification response action com.apple.UNNotificationDefaultActionIdentifier"),
            ["App launches: UserNotifications launch application"],
        );
        assert!(labels("com.apple.example", "Launch application in foreground").is_empty());
        assert_eq!(
            labels("com.apple.SpringBoard", "Executing request: <SBMainWorkspaceTransitionRequest: 0x1; eventLabel: OpenApplication(sceneID:com.apple.mobileslideshow-default)ForRequester(SpringBoard.98470)>"),
            ["App launches: OpenApplication"],
        );
        assert_eq!(labels("com.apple.FrontBoard", "Sending action(s) in update: UIOpenURLAction"),
                   ["URL opens: UIOpenURLAction"]);
    }
}
