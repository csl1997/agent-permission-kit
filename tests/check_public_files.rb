#!/usr/bin/env ruby
# frozen_string_literal: true

# Smoke check for public files: privacy scan plus template schema validation.
# Usage: ruby tests/check_public_files.rb
# Uses only the Ruby standard library. Never prints matched text, document
# values, or parser excerpts; only file names, line numbers, and field names.
# Loadable as a library (see tests/check_public_files_test.rb); the CLI runs
# only when this file is executed directly.

require "date"
require "yaml"

module PublicFilesCheck
  ROOT = File.expand_path("..", __dir__)
  TEMPLATE = "templates/agent-permission.example.yaml"
  POLICY = "policy/POLICY.md"
  RULE_BLOCK = "templates/rule_block.md"
  LICENSE = "LICENSE"
  READMES = ["README.md", "README.zh-CN.md"].freeze

  FILES = [
    ".gitignore",
    *READMES,
    LICENSE,
    POLICY,
    TEMPLATE,
    RULE_BLOCK,
    "docs/threat_model.md",
    "tests/check_public_files.rb",
    "tests/check_public_files_test.rb"
  ].freeze

  # Banned literals are written as split character classes or escapes (\x40 is
  # the at sign) so that a raw grep for the literal does not find this script.
  # Labels avoid the literals too. Generic examples such as ~/project are allowed;
  # only concrete absolute home paths are rejected.
  SENSITIVE_PATTERNS = {
    "macOS home path" => %r{/U[s]ers/[^/\s]+}i,
    "Linux home path" => %r{/h[o]me/[^/\s]+}i,
    "Windows home path" => /[A-Za-z]:\\+U[s]ers\\+[^\\\s]+/i,
    "email address" => /[A-Za-z0-9._%+-]+\x40[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/i,
    "webmail provider mention" => /\x40?gm[a]il/i,
    "personal name (S)" => /Si[l]un/i,
    "personal name (J)" => /Ja[s]on/i,
    "private persona file mention" => /\bSO[U]L\b|so[u]l\.md/i,
    "UUID-style session or task ID" => /\b\h{8}-\h{4}-\h{4}-\h{4}-\h{12}\b/i,
    "session ID" => /\bse[s]s(?:ion)?[_-][A-Za-z0-9]{12,}\b/i,
    "explicit session marker" => /\x40se[s]sion:/i,
    "task ID" => /\bt[a]sk[_-][A-Za-z0-9]{12,}\b/i,
    "short task ID" => /\b[t]_\h{8}\b/i,
    "local hash ID" => /\blo[c]al-\h{64}\b/i
  }.freeze

  # The repository account may appear only as the exact LICENSE copyright line
  # and as the exact canonical Markdown link destination in the two readmes.
  # Split so this script never contains the account verbatim.
  ACCOUNT = "csl" + "1997"
  ACCOUNT_PATTERN = Regexp.new(Regexp.escape(ACCOUNT), Regexp::IGNORECASE)
  ACCOUNT_LABEL = "repository account"
  REPO_URL = "https://github.com/#{ACCOUNT}/agent-permission-kit"
  REPO_LINK_DESTINATION = "](#{REPO_URL})"
  LICENSE_COPYRIGHT = "Copyright (c) 2026 #{ACCOUNT}"

  DANGEROUS_CATEGORIES = %w[delete_non_temp git_push external_message payment].freeze
  RULE_KEYS = %w[command_prefixes paths domains tools categories].freeze
  MATCHER_KEYS = %w[command_prefixes paths domains tools].freeze
  CATEGORY_KEYS = %w[description matchers].freeze
  CATEGORY_ID = /\A[a-z][a-z0-9_]*\z/
  LEARNED_KEYS = %w[argv match expires].freeze
  LEARNED_MATCHES = %w[exact prefix].freeze
  EXPIRES_FORMAT = /\A(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+-]\d{2}:\d{2})?\z/
  STR_TAG = "tag:yaml.org,2002:str"

  # Text shared verbatim (after whitespace normalization) by POLICY.md and
  # rule_block.md.
  SHARED_START = "<!-- shared:native-prompts:start -->"
  SHARED_END = "<!-- shared:native-prompts:end -->"

  # Focused wording checks: label => pattern, required in each listed file.
  GUIDANCE = {
    "missing or invalid expiry is ignored and noted in the task report" =>
      /missing or invalid\b[^.]*\bexpir[^.]*\bignored\b[^.]*\btask report/im,
    "an expired learned rule is treated as absent" =>
      /now\s*(?:#\s*)?>=\s*(?:#\s*)?`?expires`?[^.]*\babsent\b/im
  }.freeze
  GUIDANCE_FILES = [POLICY, TEMPLATE].freeze

  # Rule-block sentences: label => exact sentence, compared after whitespace
  # normalization.
  RULE_BLOCK_GUIDANCE = {
    "never suggest an override for a denied or refused action" =>
      "Never suggest an override for a denied or refused action.",
    "out-of-workspace paths and unlisted hosts can still require an ask " \
    "independently of always_allow and full mode" =>
      "Out-of-workspace path and unlisted host checks are independent of " \
      "`always_allow` and `full` mode and can still yield `ask`."
  }.freeze

  module_function

  # Rejects a symlink at any path component under root, not only the file itself.
  def symlinked_component?(root, rel)
    path = root
    rel.split("/").each do |part|
      path = File.join(path, part)
      return true if File.symlink?(path)
    end
    false
  end

  def read_no_follow(root, rel, errors)
    if symlinked_component?(root, rel)
      errors << "#{rel}: path contains a symlink (not followed)"
      return nil
    end
    path = File.join(root, rel)
    stat = begin
      File.lstat(path)
    rescue Errno::ENOENT
      errors << "#{rel}: missing"
      return nil
    end
    unless stat.file?
      errors << "#{rel}: not a regular file"
      return nil
    end
    flags = File::RDONLY
    flags |= File::NOFOLLOW if defined?(File::NOFOLLOW)
    text = File.open(path, flags) { |f| f.binmode.read }.force_encoding(Encoding::UTF_8)
    unless text.valid_encoding?
      errors << "#{rel}: invalid UTF-8"
      return nil
    end
    text
  rescue SystemCallError => e
    errors << "#{rel}: unreadable (#{e.class.name})"
    nil
  end

  def nonempty_string?(value)
    value.is_a?(String) && !value.strip.empty?
  end

  def string_list?(value)
    value.is_a?(Array) && value.all? { |v| nonempty_string?(v) }
  end

  def argv_list?(value)
    value.is_a?(Array) && value.all? { |argv| argv.is_a?(Array) && !argv.empty? && string_list?(argv) }
  end

  def positive_integer?(value)
    value.is_a?(Integer) && value.positive?
  end

  def dig_field(data, path)
    node = data
    path.each do |key|
      return [false, nil] unless node.is_a?(Hash) && node.key?(key)
      node = node[key]
    end
    [true, node]
  end

  # True when a mapping key node is a plain-resolving or explicitly tagged
  # string. Typed plain scalars (1, true, ~, dates) and collections are not.
  def string_key?(node)
    return false unless node.is_a?(Psych::Nodes::Scalar)
    return node.tag == STR_TAG if node.tag
    return true unless node.plain
    scanner = Psych::ScalarScanner.new(Psych::ClassLoader::Restricted.new([], []))
    scanner.tokenize(node.value).is_a?(String)
  rescue Psych::Exception, ArgumentError
    false
  end

  # Any << key scalar, whatever its quoting or tag: Psych may apply an
  # implicit merge to quoted or tagged spellings too.
  def merge_key?(node)
    node.is_a?(Psych::Nodes::Scalar) && node.value == "<<"
  end

  # Recursively rejects aliases, merge keys, non-string keys and duplicate
  # keys (compared after quoting is resolved), and requires learned rule
  # expiries to be quoted. Reports line numbers only, never node values.
  def check_ast(node, path, errors)
    line = node.start_line + 1
    case node
    when Psych::Nodes::Alias
      errors << "#{TEMPLATE}: alias on line #{line} is not allowed"
    when Psych::Nodes::Mapping
      seen = {}
      node.children.each_slice(2) do |key, value|
        key_line = key.start_line + 1
        if merge_key?(key)
          errors << "#{TEMPLATE}: merge key on line #{key_line} is not allowed"
        elsif key.is_a?(Psych::Nodes::Alias)
          errors << "#{TEMPLATE}: alias on line #{key_line} is not allowed"
        elsif !string_key?(key)
          errors << "#{TEMPLATE}: non-string mapping key on line #{key_line}"
        elsif seen.key?(key.value)
          errors << "#{TEMPLATE}: duplicate mapping key on line #{key_line}"
        else
          seen[key.value] = true
          check_ast(value, path + [key.value], errors)
        end
      end
    when Psych::Nodes::Sequence
      node.children.each_with_index { |child, i| check_ast(child, path + [i], errors) }
    when Psych::Nodes::Scalar
      if path.size == 3 && path[0] == "learned_rules" && path[1].is_a?(Integer) && path[2] == "expires" &&
         ![Psych::Nodes::Scalar::SINGLE_QUOTED, Psych::Nodes::Scalar::DOUBLE_QUOTED].include?(node.style)
        errors << "#{TEMPLATE}: learned_rules[#{path[1]}].expires must be a quoted string"
      end
    end
  end

  # Returns the single top-level mapping, or nil after recording a problem.
  def load_template(text, errors)
    documents = Psych.parse_stream(text).children
    if documents.empty?
      errors << "#{TEMPLATE}: empty document"
      return nil
    end
    if documents.size > 1
      errors << "#{TEMPLATE}: must contain exactly one YAML document"
      return nil
    end
    ast_errors = []
    check_ast(documents.first.root, [], ast_errors)
    unless ast_errors.empty?
      errors.concat(ast_errors)
      return nil
    end
    data = YAML.safe_load(text, permitted_classes: [], permitted_symbols: [], aliases: false)
    if data.nil? || data == false
      errors << "#{TEMPLATE}: document must not be empty, null or false"
      return nil
    end
    unless data.is_a?(Hash)
      errors << "#{TEMPLATE}: top level must be a mapping"
      return nil
    end
    data
  rescue Psych::Exception, ArgumentError, EncodingError
    errors << "#{TEMPLATE}: malformed YAML"
    nil
  end

  LIST_MSG = "must be a list of nonempty strings"

  # Each check: field path, failure message, predicate(value, whole document).
  FIELD_CHECKS = [
    [%w[mode], "must default to normal", ->(v, _) { v == "normal" }],
    [%w[workspaces], "must be a nonempty list of nonempty strings", ->(v, _) { string_list?(v) && !v.empty? }],
    [%w[temp_file_patterns], LIST_MSG, ->(v, _) { string_list?(v) }],
    [%w[network allowed_domains], LIST_MSG, ->(v, _) { string_list?(v) }],
    *%w[always_allow always_deny].product(RULE_KEYS).map { |section, key|
      if key == "command_prefixes"
        [[section, key], "must be a list of nonempty argv string lists", ->(v, _) { argv_list?(v) }]
      else
        [[section, key], LIST_MSG, ->(v, _) { string_list?(v) }]
      end
    },
    [%w[learning enabled], "must default to false", ->(v, _) { v == false }],
    # Dangerous categories are excluded automatically; opt-in removes that
    # automatic exclusion, so the template must not opt in to anything.
    [%w[learning categories_opt_in], "must default to an empty list", ->(v, _) { v == [] }],
    # Additive extra exclusions; dangerous categories need not be repeated.
    [%w[learning categories_excluded], LIST_MSG, ->(v, _) { string_list?(v) }],
    [%w[learning suggestion_ttl_days], "must be a positive integer", ->(v, _) { positive_integer?(v) }],
    [%w[approval_timeout_seconds], "must be a positive integer", ->(v, _) { positive_integer?(v) }],
    [%w[notify on_timeout], "must default to true", ->(v, _) { v == true }]
  ].freeze

  def scan_privacy(rel, text)
    errors = []
    SENSITIVE_PATTERNS.each do |label, regex|
      lines = []
      text.each_line.with_index(1) { |line, n| lines << n if line.match?(regex) }
      next if lines.empty?
      errors << "#{rel}: #{label} detected on line(s) #{lines.join(', ')}"
    end
    lines = []
    text.each_line.with_index(1) { |line, n| lines << n if account_line?(rel, line) }
    errors << "#{rel}: #{ACCOUNT_LABEL} detected on line(s) #{lines.join(', ')}" unless lines.empty?
    errors
  end

  # True when a line mentions the account outside its single allowed form.
  def account_line?(rel, line)
    return false unless line.match?(ACCOUNT_PATTERN)
    return line.chomp != LICENSE_COPYRIGHT if rel == LICENSE
    return line.gsub(REPO_LINK_DESTINATION, "").match?(ACCOUNT_PATTERN) if READMES.include?(rel)
    true
  end

  def check_matchers(name, matchers, custom, errors)
    unless matchers.is_a?(Hash) && (matchers.keys - MATCHER_KEYS).empty?
      errors << "#{TEMPLATE}: #{name}.matchers must be a mapping of #{MATCHER_KEYS.join(', ')}"
      return
    end
    matchers.each do |key, value|
      if key == "command_prefixes"
        next if argv_list?(value)
        errors << "#{TEMPLATE}: #{name}.matchers.#{key} must be a list of nonempty argv string lists"
      elsif !string_list?(value)
        errors << "#{TEMPLATE}: #{name}.matchers.#{key} #{LIST_MSG}"
      end
    end
    return unless custom && matchers.values.none? { |v| v.is_a?(Array) && !v.empty? }
    errors << "#{TEMPLATE}: #{name}.matchers must contain at least one selector (custom category)"
  end

  # dangerous_categories: ID => {description, matchers}. Built-ins keep their
  # textual definitions and may have empty matchers; customs need a matcher.
  # Custom IDs are never echoed; diagnostics name them by entry index.
  def check_categories(data, errors)
    unless data.key?("dangerous_categories")
      errors << "#{TEMPLATE}: missing field dangerous_categories"
      return
    end
    categories = data["dangerous_categories"]
    unless categories.is_a?(Hash)
      errors << "#{TEMPLATE}: dangerous_categories must be a mapping of category IDs to {description, matchers}"
      return
    end
    (DANGEROUS_CATEGORIES - categories.keys).each do |id|
      errors << "#{TEMPLATE}: dangerous_categories missing built-in category #{id}"
    end
    categories.each_with_index do |(id, entry), i|
      unless id.is_a?(String) && id.match?(CATEGORY_ID)
        errors << "#{TEMPLATE}: dangerous_categories has an invalid category ID " \
                  "(use lowercase letters, digits and underscores)"
        next
      end
      builtin = DANGEROUS_CATEGORIES.include?(id)
      name = builtin ? "dangerous_categories.#{id}" : "dangerous_categories[custom entry #{i}]"
      unless entry.is_a?(Hash) && (entry.keys - CATEGORY_KEYS).empty?
        errors << "#{TEMPLATE}: #{name} must be a mapping with only description and matchers"
        next
      end
      CATEGORY_KEYS.each do |key|
        errors << "#{TEMPLATE}: #{name} missing field #{key}" unless entry.key?(key)
      end
      if entry.key?("description") && !nonempty_string?(entry["description"])
        errors << "#{TEMPLATE}: #{name}.description must be a nonempty string"
      end
      if entry.key?("matchers")
        check_matchers(name, entry["matchers"], !builtin, errors)
      end
    end
  end

  # Returns a problem description for an expires value, or nil when valid.
  # Syntax: YYYY-MM-DDTHH:MM:SS, optional fraction, explicit zone; seconds
  # 00-59; dates in the proleptic Gregorian calendar.
  def expires_problem(value)
    return "must be a quoted string" unless value.is_a?(String)
    match = EXPIRES_FORMAT.match(value)
    return "must be an ISO 8601 timestamp with seconds (YYYY-MM-DDTHH:MM:SS)" unless match
    year, month, day, hour, minute, second = match.captures.first(6).map(&:to_i)
    zone = match[7]
    return "must end with Z or a +HH:MM/-HH:MM offset" if zone.nil?
    return "has an invalid calendar date" unless Date.valid_date?(year, month, day, Date::GREGORIAN)
    return "has an invalid time of day" unless hour <= 23 && minute <= 59 && second <= 59
    if zone != "Z"
      offset_hour, offset_minute = zone[1..].split(":").map(&:to_i)
      return "has an invalid offset" unless offset_hour <= 23 && offset_minute <= 59
    end
    nil
  end

  # learned_rules: owner-applied list of {argv, match (optional), expires}.
  def check_learned_rules(data, errors)
    unless data.key?("learned_rules")
      errors << "#{TEMPLATE}: missing field learned_rules"
      return
    end
    rules = data["learned_rules"]
    unless rules.is_a?(Array)
      errors << "#{TEMPLATE}: learned_rules must be a list"
      return
    end
    rules.each_with_index do |rule, i|
      name = "learned_rules[#{i}]"
      unless rule.is_a?(Hash)
        errors << "#{TEMPLATE}: #{name} must be a mapping"
        next
      end
      errors << "#{TEMPLATE}: #{name} has unknown field(s)" unless (rule.keys - LEARNED_KEYS).empty?
      if !rule.key?("argv")
        errors << "#{TEMPLATE}: #{name} missing field argv"
      elsif !(string_list?(rule["argv"]) && !rule["argv"].empty?)
        errors << "#{TEMPLATE}: #{name}.argv must be a nonempty list of nonempty strings"
      end
      if rule.key?("match") && !LEARNED_MATCHES.include?(rule["match"])
        errors << "#{TEMPLATE}: #{name}.match must be exact or prefix when present"
      end
      if !rule.key?("expires")
        errors << "#{TEMPLATE}: #{name} missing field expires"
      elsif (problem = expires_problem(rule["expires"]))
        errors << "#{TEMPLATE}: #{name}.expires #{problem}"
      end
    end
  end

  # Validates template text and returns a list of error strings.
  def validate_template(text)
    errors = []
    data = load_template(text, errors)
    return errors unless data
    FIELD_CHECKS.each do |path, message, valid|
      found, value = dig_field(data, path)
      name = path.join(".")
      if !found
        errors << "#{TEMPLATE}: missing field #{name}"
      elsif !valid.call(value, data)
        errors << "#{TEMPLATE}: #{name} #{message}"
      end
    end
    check_categories(data, errors)
    check_learned_rules(data, errors)
    errors
  end

  def shared_block(text)
    start = text.index(SHARED_START)
    finish = start && text.index(SHARED_END, start)
    return nil unless finish
    text[(start + SHARED_START.size)...finish].split.join(" ")
  end

  # Checks required wording given a hash of relative path => text.
  def check_guidance(contents)
    errors = []
    GUIDANCE_FILES.each do |rel|
      next unless (text = contents[rel])
      GUIDANCE.each do |label, regex|
        errors << "#{rel}: missing guidance: #{label}" unless text.match?(regex)
      end
    end
    if (text = contents[RULE_BLOCK])
      normalized = text.split.join(" ")
      RULE_BLOCK_GUIDANCE.each do |label, sentence|
        errors << "#{RULE_BLOCK}: missing guidance: #{label}" unless normalized.include?(sentence)
      end
    end
    blocks = [POLICY, RULE_BLOCK].map do |rel|
      next unless contents[rel]
      block = shared_block(contents[rel])
      errors << "#{rel}: missing shared native-prompt block" unless block
      block
    end
    if blocks.all? && blocks.uniq.size > 1
      errors << "#{POLICY} and #{RULE_BLOCK}: shared native-prompt block wording differs"
    end
    errors
  end

  # Returns [errors, number of files scanned].
  def run(root = ROOT)
    errors = []
    contents = {}
    FILES.each do |rel|
      text = read_no_follow(root, rel, errors)
      contents[rel] = text if text
    end
    contents.each { |rel, text| errors.concat(scan_privacy(rel, text)) }
    errors.concat(validate_template(contents[TEMPLATE])) if contents[TEMPLATE]
    errors.concat(check_guidance(contents))
    [errors, contents.size]
  end
end

if File.expand_path($PROGRAM_NAME) == File.expand_path(__FILE__)
  errors, count = PublicFilesCheck.run
  if errors.empty?
    puts "OK: public file check passed (#{count} files scanned, template valid)"
    exit 0
  else
    warn "FAIL: public file check found #{errors.size} problem(s):"
    errors.each { |e| warn "  - #{e}" }
    exit 1
  end
end
