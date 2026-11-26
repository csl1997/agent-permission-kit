#!/usr/bin/env ruby
# frozen_string_literal: true

# Unit tests for tests/check_public_files.rb. All fixtures are in-memory
# strings; nothing is written to disk.
# Usage: ruby tests/check_public_files_test.rb

require "minitest/autorun"
require_relative "check_public_files"

class CheckPublicFilesTest < Minitest::Test
  C = PublicFilesCheck
  T = C::TEMPLATE

  BASE = <<~YAML
    mode: normal
    workspaces:
      - ~/project
    temp_file_patterns: []
    network:
      allowed_domains: []
    always_allow:
      command_prefixes: []
      paths: []
      domains: []
      tools: []
      categories: []
    always_deny:
      command_prefixes: []
      paths: []
      domains: []
      tools: []
      categories: []
    dangerous_categories:
      delete_non_temp:
        description: Removing content that is not temp.
        matchers: {}
      git_push:
        description: Publishing refs to a remote.
        matchers: {}
      external_message:
        description: Sending content outside.
        matchers: {}
      payment:
        description: Spending money.
        matchers: {}
    learned_rules: []
    learning:
      enabled: false
      categories_opt_in: []
      categories_excluded: []
      suggestion_ttl_days: 7
    approval_timeout_seconds: 120
    notify:
      on_timeout: true
  YAML

  CUSTOM = <<~YAML
      deploy_config:
        description: Changing deployment settings.
        matchers:
          paths: ["deploy/**"]
  YAML

  # Diagnostic label for the custom entry added by with_custom (after the four
  # built-ins); custom IDs themselves are never echoed.
  CUSTOM_NAME = "dangerous_categories[custom entry 4]"

  def validate(text)
    C.validate_template(text)
  end

  def assert_valid(text)
    assert_equal [], validate(text)
  end

  def assert_error(text, message)
    errors = validate(text)
    assert_includes errors, "#{T}: #{message}", "got: #{errors.inspect}"
  end

  # 1-based line number of the nth occurrence of a full line.
  def line_of(text, line, nth = 1)
    hits = text.lines.each_with_index.select { |l, _| l.chomp == line }
    hits.fetch(nth - 1)[1] + 1
  end

  def with_learned(entries)
    BASE.sub("learned_rules: []\n", "learned_rules:\n#{entries}")
  end

  def learned(expires_line, extra = "")
    with_learned("  - argv: [\"git\", \"status\"]\n#{extra}#{expires_line}")
  end

  def with_custom(block = CUSTOM)
    BASE.sub("learned_rules: []\n", "#{block}learned_rules: []\n")
  end

  # --- repository and CLI ---------------------------------------------------

  def test_repository_files_pass
    errors, count = C.run
    assert_equal [], errors
    assert_equal C::FILES.size, count
  end

  def test_test_file_is_scanned
    assert_includes C::FILES, "tests/check_public_files_test.rb"
    assert_includes C::FILES, "tests/check_public_files.rb"
    assert_includes C::FILES, "LICENSE"
  end

  def test_base_fixture_is_valid
    assert_valid BASE
  end

  # --- duplicate keys and AST restrictions ----------------------------------

  def test_duplicate_root_key_plain
    text = "#{BASE}mode: normal\n"
    assert_error text, "duplicate mapping key on line #{line_of(text, 'mode: normal', 2)}"
  end

  def test_duplicate_root_key_quoted_and_plain
    text = "#{BASE}\"mode\": normal\n"
    assert_error text, "duplicate mapping key on line #{line_of(text, '"mode": normal')}"
  end

  def test_duplicate_root_key_single_quoted
    text = "#{BASE}'learning': {}\n"
    assert_error text, "duplicate mapping key on line #{line_of(text, "'learning': {}")}"
  end

  def test_duplicate_nested_key
    text = BASE.sub("always_allow:\n", "always_allow:\n  \"paths\": []\n")
    assert_error text, "duplicate mapping key on line #{line_of(text, '  paths: []')}"
  end

  def test_duplicate_deeply_nested_key
    text = BASE.sub("    description: Spending money.\n",
                    "    description: Spending money.\n    description: Again.\n")
    assert_error text, "duplicate mapping key on line #{line_of(text, '    description: Again.')}"
  end

  def test_duplicate_detected_before_safe_load
    # safe_load alone would silently keep the last value and pass.
    text = BASE.sub("mode: normal\n", "mode: full\n") + "mode: normal\n"
    errors = validate(text)
    assert_equal 1, errors.size, errors.inspect
    assert_match(/duplicate mapping key/, errors.first)
  end

  def test_duplicate_diagnostic_omits_raw_key
    text = "#{BASE}secret_marker_key: 1\nsecret_marker_key: 2\n"
    errors = validate(text)
    refute_empty errors
    errors.each { |e| refute_includes e, "secret_marker" }
  end

  def test_alias_rejected
    text = BASE.sub("temp_file_patterns: []\n", "temp_file_patterns: &a []\n")
               .sub("  allowed_domains: []\n", "  allowed_domains: *a\n")
    assert_error text, "alias on line #{line_of(text, '  allowed_domains: *a')} is not allowed"
  end

  def test_merge_key_rejected
    text = BASE.sub("notify:\n", "notify:\n  <<: {}\n")
    assert_error text, "merge key on line #{line_of(text, '  <<: {}')} is not allowed"
  end

  def test_quoted_or_tagged_merge_key_rejected
    ["\"<<\": {}", "'<<': {}", "!!str <<: {}", "!!merge <<: {}"].each do |entry|
      text = BASE.sub("notify:\n", "notify:\n  #{entry}\n")
      assert_error text, "merge key on line #{line_of(text, "  #{entry}")} is not allowed"
    end
  end

  def test_non_string_keys_rejected
    ["1: x", "true: x", "~: x", "!!int 2: x", "2026-01-01: x"].each do |line|
      text = "#{BASE}#{line}\n"
      assert_error text, "non-string mapping key on line #{line_of(text, line)}"
    end
  end

  def test_typed_key_collision_rejected
    text = "#{BASE}\"1\": a\n1: b\n"
    assert_error text, "non-string mapping key on line #{line_of(text, '1: b')}"
  end

  def test_quoted_typed_looking_key_is_a_string
    assert_valid BASE.sub("notify:\n", "notify:\n  \"true\": false\n")
  end

  def test_malformed_and_multi_document
    assert_error "mode: [\n", "malformed YAML"
    assert_error "#{BASE}---\nmode: normal\n", "must contain exactly one YAML document"
    assert_error "", "empty document"
  end

  # --- learned rules ---------------------------------------------------------

  def test_learned_exact_default_valid
    assert_valid learned("    expires: \"2026-12-31T23:59:59Z\"\n")
  end

  def test_learned_explicit_prefix_valid
    assert_valid learned("    expires: '2026-12-31T18:00:00+02:00'\n", "    match: prefix\n")
  end

  def test_learned_explicit_exact_and_fraction_valid
    assert_valid learned("    expires: \"2026-12-31T23:59:59.250-05:30\"\n", "    match: exact\n")
  end

  def test_learned_missing_expires
    assert_error learned(""), "learned_rules[0] missing field expires"
  end

  def test_learned_unquoted_expires
    assert_error learned("    expires: 2026-12-31T23:59:59Z\n"),
                 "learned_rules[0].expires must be a quoted string"
  end

  def test_learned_timezone_less
    assert_error learned("    expires: \"2026-12-31T23:59:59\"\n"),
                 "learned_rules[0].expires must end with Z or a +HH:MM/-HH:MM offset"
  end

  def test_learned_without_seconds_or_time
    ["2026-12-31T23:59Z", "2026-12-31", "next week", "2026-12-31 23:59:59Z"].each do |value|
      assert_error learned("    expires: \"#{value}\"\n"),
                   "learned_rules[0].expires must be an ISO 8601 timestamp with seconds (YYYY-MM-DDTHH:MM:SS)"
    end
  end

  def test_learned_invalid_date
    ["2026-02-30T00:00:00Z", "2026-13-01T00:00:00Z", "2026-00-10T00:00:00Z"].each do |value|
      assert_error learned("    expires: \"#{value}\"\n"), "learned_rules[0].expires has an invalid calendar date"
    end
  end

  def test_learned_proleptic_gregorian_date
    # Dropped by the 1582 Julian-to-Gregorian reform, but valid proleptically.
    assert_valid learned("    expires: \"1582-10-10T00:00:00Z\"\n")
    assert_error learned("    expires: \"1900-02-29T00:00:00Z\"\n"),
                 "learned_rules[0].expires has an invalid calendar date"
  end

  def test_learned_invalid_time
    ["2026-12-31T24:00:00Z", "2026-12-31T23:60:00Z", "2026-12-31T23:59:60Z"].each do |value|
      assert_error learned("    expires: \"#{value}\"\n"), "learned_rules[0].expires has an invalid time of day"
    end
  end

  def test_learned_invalid_offset
    ["2026-12-31T23:59:59+24:00", "2026-12-31T23:59:59+05:60"].each do |value|
      assert_error learned("    expires: \"#{value}\"\n"), "learned_rules[0].expires has an invalid offset"
    end
  end

  def test_learned_malformed_offset_shape
    assert_error learned("    expires: \"2026-12-31T23:59:59+0200\"\n"),
                 "learned_rules[0].expires must be an ISO 8601 timestamp with seconds (YYYY-MM-DDTHH:MM:SS)"
  end

  def test_learned_bad_match
    assert_error learned("    expires: \"2026-12-31T23:59:59Z\"\n", "    match: glob\n"),
                 "learned_rules[0].match must be exact or prefix when present"
  end

  def test_learned_bad_argv
    text = with_learned("  - argv: []\n    expires: \"2026-12-31T23:59:59Z\"\n")
    assert_error text, "learned_rules[0].argv must be a nonempty list of nonempty strings"
    text = with_learned("  - argv: git status\n    expires: \"2026-12-31T23:59:59Z\"\n")
    assert_error text, "learned_rules[0].argv must be a nonempty list of nonempty strings"
    text = with_learned("  - expires: \"2026-12-31T23:59:59Z\"\n")
    assert_error text, "learned_rules[0] missing field argv"
  end

  def test_learned_unknown_field_and_shape
    assert_error learned("    expires: \"2026-12-31T23:59:59Z\"\n", "    decision: deny\n"),
                 "learned_rules[0] has unknown field(s)"
    assert_error with_learned("  - just text\n"), "learned_rules[0] must be a mapping"
    assert_error BASE.sub("learned_rules: []\n", "learned_rules: {}\n"), "learned_rules must be a list"
    assert_error BASE.sub("learned_rules: []\n", ""), "missing field learned_rules"
  end

  def test_learned_second_entry_indexed
    entries = "  - argv: [\"git\", \"status\"]\n    expires: \"2026-12-31T23:59:59Z\"\n" \
              "  - argv: [\"git\", \"log\"]\n    match: prefix\n"
    assert_error with_learned(entries), "learned_rules[1] missing field expires"
  end

  # --- dangerous categories --------------------------------------------------

  def test_categories_old_list_form_rejected
    text = BASE.sub(/^dangerous_categories:\n(?:  .*\n)+/,
                    "dangerous_categories:\n  - delete_non_temp\n  - git_push\n  - external_message\n  - payment\n")
    assert_error text, "dangerous_categories must be a mapping of category IDs to {description, matchers}"
  end

  def test_missing_builtin_category
    text = BASE.sub("  payment:\n    description: Spending money.\n    matchers: {}\n", "")
    assert_error text, "dangerous_categories missing built-in category payment"
  end

  def test_malformed_builtin_category
    text = BASE.sub("  git_push:\n    description: Publishing refs to a remote.\n    matchers: {}\n",
                    "  git_push: true\n")
    assert_error text, "dangerous_categories.git_push must be a mapping with only description and matchers"
    text = BASE.sub("    description: Publishing refs to a remote.\n", "")
    assert_error text, "dangerous_categories.git_push missing field description"
    text = BASE.sub("    description: Publishing refs to a remote.\n", "    description: \" \"\n")
    assert_error text, "dangerous_categories.git_push.description must be a nonempty string"
    text = BASE.sub("    description: Spending money.\n    matchers: {}\n", "    description: Spending money.\n")
    assert_error text, "dangerous_categories.payment missing field matchers"
    text = BASE.sub("    description: Spending money.\n    matchers: {}\n",
                    "    description: Spending money.\n    matchers: []\n")
    assert_error text, "dangerous_categories.payment.matchers must be a mapping of command_prefixes, paths, domains, tools"
  end

  def test_builtin_extra_matchers_supplement
    text = BASE.sub("    description: Publishing refs to a remote.\n    matchers: {}\n",
                    "    description: Publishing refs to a remote.\n    matchers:\n" \
                    "      command_prefixes: [[\"git\", \"push\"]]\n      domains: [\"example.com\"]\n")
    assert_valid text
  end

  def test_custom_category_valid_without_repeating_in_exclusions
    text = with_custom
    assert_valid text
    refute_match(/deploy_config/, text[/^learning:\n(?:  .*\n)+/])
  end

  def test_custom_category_needs_matcher
    block = "  deploy_config:\n    description: Changing deployment settings.\n    matchers: {}\n"
    assert_error with_custom(block),
                 "#{CUSTOM_NAME}.matchers must contain at least one selector (custom category)"
    block = "  deploy_config:\n    description: Changing deployment settings.\n    matchers:\n      paths: []\n"
    assert_error with_custom(block),
                 "#{CUSTOM_NAME}.matchers must contain at least one selector (custom category)"
  end

  def test_custom_category_missing_description
    block = "  deploy_config:\n    matchers:\n      paths: [\"deploy/**\"]\n"
    assert_error with_custom(block), "#{CUSTOM_NAME} missing field description"
  end

  def test_matcher_selector_types
    block = "  deploy_config:\n    description: D.\n    matchers:\n      categories: [\"payment\"]\n"
    assert_error with_custom(block),
                 "#{CUSTOM_NAME}.matchers must be a mapping of command_prefixes, paths, domains, tools"
    block = "  deploy_config:\n    description: D.\n    matchers:\n      command_prefixes: [\"deploy\"]\n"
    assert_error with_custom(block),
                 "#{CUSTOM_NAME}.matchers.command_prefixes must be a list of nonempty argv string lists"
    block = "  deploy_config:\n    description: D.\n    matchers:\n      domains: \"example.com\"\n"
    assert_error with_custom(block),
                 "#{CUSTOM_NAME}.matchers.domains must be a list of nonempty strings"
  end

  def test_invalid_category_id_not_echoed
    block = "  \"Bad ID!\":\n    description: D.\n    matchers:\n      paths: [\"x/**\"]\n"
    errors = validate(with_custom(block))
    assert_includes errors, "#{T}: dangerous_categories has an invalid category ID (use lowercase letters, digits and underscores)"
    errors.each { |e| refute_includes e, "Bad ID" }
  end

  def test_valid_custom_category_id_not_echoed_on_failure
    block = "  secret_marker_category:\n    description: D.\n    matchers: {}\n"
    errors = validate(with_custom(block))
    assert_includes errors,
                    "#{T}: #{CUSTOM_NAME}.matchers must contain at least one selector (custom category)"
    errors.each { |e| refute_includes e, "secret_marker" }
  end

  def test_builtin_category_id_retained_in_diagnostics
    text = BASE.sub("    description: Spending money.\n", "    description: \" \"\n")
    assert_error text, "dangerous_categories.payment.description must be a nonempty string"
  end

  # --- learning --------------------------------------------------------------

  def test_learning_fields
    assert_error BASE.sub("  categories_opt_in: []\n", "  categories_opt_in: [git_push]\n"),
                 "learning.categories_opt_in must default to an empty list"
    assert_error BASE.sub("  categories_opt_in: []\n", ""), "missing field learning.categories_opt_in"
    assert_error BASE.sub("  categories_excluded: []\n", "  categories_excluded: payment\n"),
                 "learning.categories_excluded must be a list of nonempty strings"
    assert_valid BASE.sub("  categories_excluded: []\n", "  categories_excluded: [build_cache]\n")
    assert_error BASE.sub("  enabled: false\n", "  enabled: true\n"), "learning.enabled must default to false"
  end

  def test_original_field_checks_preserved
    assert_error BASE.sub("mode: normal\n", "mode: full\n"), "mode must default to normal"
    assert_error BASE.sub("approval_timeout_seconds: 120\n", "approval_timeout_seconds: 0\n"),
                 "approval_timeout_seconds must be a positive integer"
    assert_error BASE.sub("  command_prefixes: []\n", "  command_prefixes: [\"git\"]\n"),
                 "always_allow.command_prefixes must be a list of nonempty argv string lists"
  end

  # --- guidance wording ------------------------------------------------------

  def repo_text(rel)
    errors = []
    text = C.read_no_follow(C::ROOT, rel, errors)
    assert_equal [], errors
    text
  end

  def guidance_contents
    [C::POLICY, C::RULE_BLOCK, T].to_h { |rel| [rel, repo_text(rel)] }
  end

  def test_guidance_present_in_repository
    assert_equal [], C.check_guidance(guidance_contents)
  end

  def test_missing_expiry_guidance_required_in_policy_and_template
    [C::POLICY, T].each do |rel|
      contents = guidance_contents
      contents[rel] = contents[rel].gsub(/task report/i, "summary")
      assert_includes C.check_guidance(contents),
                      "#{rel}: missing guidance: missing or invalid expiry is ignored and noted in the task report"
    end
  end

  def test_expired_rule_absent_guidance_required
    [C::POLICY, T].each do |rel|
      contents = guidance_contents
      contents[rel] = contents[rel].gsub(/absent/i, "kept")
      assert_includes C.check_guidance(contents),
                      "#{rel}: missing guidance: an expired learned rule is treated as absent"
    end
  end

  def test_shared_native_prompt_block_must_match
    contents = guidance_contents
    contents[C::RULE_BLOCK] = contents[C::RULE_BLOCK].sub(/never\s+suppresses/, "may suppress")
    assert_includes C.check_guidance(contents),
                    "#{C::POLICY} and #{C::RULE_BLOCK}: shared native-prompt block wording differs"
    contents = guidance_contents
    contents[C::POLICY] = contents[C::POLICY].sub(C::SHARED_START, "")
    assert_includes C.check_guidance(contents), "#{C::POLICY}: missing shared native-prompt block"
  end

  # Removes a sentence regardless of how it is wrapped or indented.
  def without_sentence(text, sentence)
    text.gsub(Regexp.new(sentence.split.map { |word| Regexp.escape(word) }.join("\\s+")), "")
  end

  def assert_rule_block_sentence_required(sentence, label)
    contents = guidance_contents
    original = contents[C::RULE_BLOCK]
    contents[C::RULE_BLOCK] = without_sentence(original, sentence)
    assert_includes C.check_guidance(contents), "#{C::RULE_BLOCK}: missing guidance: #{label}"
    refute_equal original, contents[C::RULE_BLOCK], "sentence not found in #{C::RULE_BLOCK}"
  end

  def test_no_override_after_denial_guidance_required_in_rule_block
    assert_rule_block_sentence_required(
      "Never suggest an override for a denied or refused action.",
      "never suggest an override for a denied or refused action"
    )
  end

  def test_scope_checks_independent_guidance_required_in_rule_block
    assert_rule_block_sentence_required(
      "Out-of-workspace path and unlisted host checks are independent of `always_allow` " \
      "and `full` mode and can still yield `ask`.",
      "out-of-workspace paths and unlisted hosts can still require an ask " \
      "independently of always_allow and full mode"
    )
  end

  # --- privacy scan ----------------------------------------------------------

  def test_privacy_scan_reports_line_without_text
    home = "/" + "U" + "sers/" + "someone/x"
    errors = C.scan_privacy("doc.md", "ok\n#{home}\n")
    assert_equal ["doc.md: macOS home path detected on line(s) 2"], errors
    assert_equal [], C.scan_privacy("doc.md", "~/project\n")
  end

  # The authorized repository account, split so this file never contains it
  # verbatim.
  ACCOUNT = "csl" + "1997"
  LICENSE_LINE = "Copyright (c) 2026 #{ACCOUNT}"
  REPO_URL = "https://github.com/#{ACCOUNT}/agent-permission-kit"
  READMES = ["README.md", "README.zh-CN.md"].freeze

  def account_error(rel, lines)
    "#{rel}: repository account detected on line(s) #{lines}"
  end

  def test_account_allowed_in_license_copyright_line
    assert_equal [], C.scan_privacy("LICENSE", "MIT License\n\n#{LICENSE_LINE}\n\nPermission...\n")
  end

  def test_account_allowed_as_readme_repo_link_destination
    READMES.each do |rel|
      assert_equal [], C.scan_privacy(rel, "# Kit\n\nSource: [repo](#{REPO_URL})\n")
    end
  end

  def test_account_detected_in_ordinary_text
    ["doc.md", "LICENSE", *READMES].each do |rel|
      assert_equal [account_error(rel, 2)], C.scan_privacy(rel, "ok\nmaintained by #{ACCOUNT}\n")
    end
    assert_equal [account_error("doc.md", 1)], C.scan_privacy("doc.md", "#{ACCOUNT.upcase}\n")
  end

  def test_account_allowed_forms_rejected_in_wrong_file
    assert_equal [account_error("README.md", 1)], C.scan_privacy("README.md", "#{LICENSE_LINE}\n")
    assert_equal [account_error("LICENSE", 1)], C.scan_privacy("LICENSE", "[repo](#{REPO_URL})\n")
    [C::POLICY, "docs/threat_model.md", "tests/check_public_files_test.rb"].each do |rel|
      assert_equal [account_error(rel, 1)], C.scan_privacy(rel, "[repo](#{REPO_URL})\n")
      assert_equal [account_error(rel, 1)], C.scan_privacy(rel, "#{LICENSE_LINE}\n")
    end
  end

  def test_account_detected_in_suffixed_or_altered_allowed_forms
    ["#{REPO_URL}/issues", "#{REPO_URL}.git", "#{REPO_URL}Fork", "#{REPO_URL}#readme"].each do |url|
      assert_equal [account_error("README.md", 1)], C.scan_privacy("README.md", "[repo](#{url})\n")
    end
    assert_equal [account_error("README.md", 1)], C.scan_privacy("README.md", "See #{REPO_URL} now\n")
    ["#{LICENSE_LINE} and others", "#{LICENSE_LINE}0", "Copyright (c) 2025 #{ACCOUNT}"].each do |line|
      assert_equal [account_error("LICENSE", 1)], C.scan_privacy("LICENSE", "#{line}\n")
    end
  end

  def test_account_repeated_on_allowed_line_detected
    assert_equal [account_error("README.md", 1)],
                 C.scan_privacy("README.md", "[repo](#{REPO_URL}) by #{ACCOUNT}\n")
    assert_equal [account_error("LICENSE", 1)], C.scan_privacy("LICENSE", "#{LICENSE_LINE} #{LICENSE_LINE}\n")
  end

  def test_account_scan_leaves_other_patterns_unchanged
    home = "/" + "U" + "sers/" + "someone/x"
    assert_equal ["README.md: macOS home path detected on line(s) 2"],
                 C.scan_privacy("README.md", "[repo](#{REPO_URL})\n#{home}\n")
  end
end
