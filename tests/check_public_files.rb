#!/usr/bin/env ruby
# frozen_string_literal: true

# Smoke check for public files: privacy scan plus template schema validation.
# Usage: ruby tests/check_public_files.rb
# Uses only the Ruby standard library. Never prints matched text, document
# values, or parser excerpts; only file names, line numbers, and field names.

require "yaml"

ROOT = File.expand_path("..", __dir__)
TEMPLATE = "templates/agent-permission.example.yaml"

FILES = [
  ".gitignore",
  "README.md",
  "README.zh-CN.md",
  "policy/POLICY.md",
  TEMPLATE,
  "templates/rule_block.md",
  "docs/threat_model.md",
  "tests/check_public_files.rb"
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

DANGEROUS_CATEGORIES = %w[delete_non_temp git_push external_message payment].freeze
RULE_KEYS = %w[command_prefixes paths domains tools categories].freeze

errors = []

# Rejects a symlink at any path component under ROOT, not only the file itself.
def symlinked_component?(rel)
  path = ROOT
  rel.split("/").each do |part|
    path = File.join(path, part)
    return true if File.symlink?(path)
  end
  false
end

def read_no_follow(rel, errors)
  if symlinked_component?(rel)
    errors << "#{rel}: path contains a symlink (not followed)"
    return nil
  end
  path = File.join(ROOT, rel)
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
  [%w[dangerous_categories], "must be a list of nonempty strings including every required category",
   ->(v, _) { string_list?(v) && (DANGEROUS_CATEGORIES - v).empty? }],
  [%w[learning enabled], "must default to false", ->(v, _) { v == false }],
  [%w[learning categories_excluded], "must be a list of nonempty strings excluding every dangerous category",
   lambda do |v, data|
     declared = data["dangerous_categories"]
     declared = [] unless string_list?(declared)
     string_list?(v) && ((DANGEROUS_CATEGORIES | declared) - v).empty?
   end],
  [%w[learning suggestion_ttl_days], "must be a positive integer", ->(v, _) { positive_integer?(v) }],
  [%w[approval_timeout_seconds], "must be a positive integer", ->(v, _) { positive_integer?(v) }],
  [%w[notify on_timeout], "must default to true", ->(v, _) { v == true }]
].freeze

contents = {}
FILES.each do |rel|
  text = read_no_follow(rel, errors)
  contents[rel] = text if text
end

contents.each do |rel, text|
  SENSITIVE_PATTERNS.each do |label, regex|
    lines = []
    text.each_line.with_index(1) { |line, n| lines << n if line.match?(regex) }
    next if lines.empty?
    errors << "#{rel}: #{label} detected on line(s) #{lines.join(', ')}"
  end
end

if (yaml_text = contents[TEMPLATE]) && (data = load_template(yaml_text, errors))
  FIELD_CHECKS.each do |path, message, valid|
    found, value = dig_field(data, path)
    name = path.join(".")
    if !found
      errors << "#{TEMPLATE}: missing field #{name}"
    elsif !valid.call(value, data)
      errors << "#{TEMPLATE}: #{name} #{message}"
    end
  end
end

if errors.empty?
  puts "OK: public file check passed (#{contents.size} files scanned, template valid)"
  exit 0
else
  warn "FAIL: public file check found #{errors.size} problem(s):"
  errors.each { |e| warn "  - #{e}" }
  exit 1
end
