//! Runs the checked-in render-v1 conformance cases against the Rust renderer.

use std::collections::{BTreeMap, BTreeSet};

use djanki_parser::json::{self, Json};
use djanki_parser::render::render_html;

const FIXTURE: &str = include_str!("../../../apps/parser/contracts/render-v1.json");

#[test]
fn rust_renderer_satisfies_render_v1() {
    let contract = json::parse(FIXTURE).expect("fixture must be valid JSON");
    assert_eq!(
        contract.get("contract").and_then(Json::as_str),
        Some("wikitext-renderer")
    );
    match contract.get("version") {
        Some(Json::Number(version)) => assert_eq!(*version, 1.0),
        other => panic!("version must be numeric, got {other:?}"),
    }
    let cases = contract
        .get("cases")
        .and_then(Json::as_array)
        .expect("cases array");
    assert!(cases.len() >= 10);

    for case in cases {
        let name = case.get("name").and_then(Json::as_str).unwrap();
        let wikitext = case.get("wikitext").and_then(Json::as_str).unwrap();
        let expected = case.get("html").and_then(Json::as_str).unwrap();
        let mut images = BTreeMap::new();
        if let Some(Json::Object(entries)) = case.get("images") {
            for (name, url) in entries {
                if let Some(url) = url.as_str() {
                    images.insert(name.clone(), url.to_string());
                }
            }
        }
        let existing_titles = case
            .get("existing_titles")
            .and_then(Json::as_array)
            .map(|entries| {
                entries
                    .iter()
                    .filter_map(Json::as_str)
                    .map(str::to_string)
                    .collect::<BTreeSet<String>>()
            });
        assert_eq!(
            render_html(
                wikitext,
                "/wiki/",
                &images,
                &BTreeMap::new(),
                existing_titles.as_ref()
            ),
            expected,
            "{name}"
        );
    }
}

#[test]
fn custom_link_prefix_is_honoured() {
    assert_eq!(
        render_html("[[Foo]]", "/p/", &BTreeMap::new(), &BTreeMap::new(), None),
        "<p><a href=\"/p/Foo\">Foo</a></p>"
    );
}
