source 'https://rubygems.org'

ruby '>= 3.3.0', '< 4.1.0'

# Ruby releases before the November 2026 security patches contain RCE vulnerabilities.
fixed_ruby_versions = {'3.3' => '3.3.14', '3.4' => '3.4.13', '4.0' => '4.0.10'}
ruby_series = RUBY_VERSION.split('.').first(2).join('.')
minimum_ruby_version = fixed_ruby_versions[ruby_series]
if minimum_ruby_version && Gem::Version.new(RUBY_VERSION) < Gem::Version.new(minimum_ruby_version)
  abort "Ruby #{RUBY_VERSION} is vulnerable; use #{minimum_ruby_version} or a newer patch release"
end

gem 'rails', '8.1.4.1'
# Update with the reviewed Rails JSON encoder profiles and their source hashes.
gem 'json', '3.3.0', require: false
gem 'rouge', '~> 5.0'
gem 'mini_mime', '~> 1.1.0'
gem "actionpack-xml_parser"
gem 'roadie-rails', '~> 3.4.0'
# css_parser 3.3.0 fixes SSRF, local-file read, and ReDoS advisories.
gem 'css_parser', '>= 3.3.0', require: false
gem 'marcel', '>= 1.2.1', '< 2.0'
gem 'mail', '~> 2.9.0', '>= 2.9.1'
gem 'nokogiri', '~> 1.19.7'
gem 'i18n', '~> 1.15.2'
gem 'rbpdf', '~> 1.21.4'
gem 'addressable'
gem 'rubyzip', '~> 3.9.0'
gem 'propshaft', '~> 1.3.0'
gem 'rack', '>= 3.2.9'
gem "stimulus-rails", "~> 1.3"
gem "importmap-rails", "~> 2.0"
gem 'commonmarker', '~> 3.0.0', force_ruby_platform: Gem.win_platform?
gem "doorkeeper", "~> 5.9.9"
gem "bcrypt", require: false
gem "doorkeeper-i18n", "~> 5.2"
gem "requestjs-rails", "~> 0.0.13"

#  Ruby Standard Gems
gem 'csv', '~> 3.3.5'
gem 'net-imap', '~> 0.6.9'
gem 'net-pop', '~> 0.1.2'
gem 'net-smtp', '~> 0.5.1'
gem 'ostruct'

# Windows does not include zoneinfo files, so bundle the tzinfo-data gem
gem 'tzinfo-data', platforms: [:mingw, :x64_mingw, :mswin]

# TOTP-based 2-factor authentication
gem 'rotp', '>= 5.0.0'
gem 'rqrcode'

# HTML sanitization
gem "sanitize", "~> 7.0", ">= 7.0.4"

# Optional gem for LDAP authentication
group :ldap do
  gem 'net-ldap', '~> 0.21.0'
end

# Optional gem for exporting the gantt to a PNG file
group :minimagick do
  gem 'mini_magick', '~> 5.4.1'
end

# Include database gems for the adapters found in the database
# configuration file
database_file = File.join(File.dirname(__FILE__), "config/database.yml")
if File.exist?(database_file)
  database_config = File.read(database_file)

  # Requiring libraries in a Gemfile may cause Bundler warnings or
  # unexpected behavior, especially if multiple gem versions are available.
  # So, process database.yml through ERB only if it contains ERB syntax
  # in the adapter setting. See https://www.redmine.org/issues/41749.
  if database_config.match?(/^ *adapter: *<%=/)
    require 'erb'
    database_config = ERB.new(database_config).result
  end

  adapters = database_config.scan(/^ *adapter: *(.*)/).flatten.uniq
  if adapters.any?
    adapters.each do |adapter|
      case adapter.strip
      when /mysql2/
        gem 'mysql2', '~> 0.5.0'
        gem "with_advisory_lock"
      when /trilogy/
        gem 'trilogy', '~> 2.13.3'
        gem "with_advisory_lock"
      when /postgresql/
        gem 'pg', '~> 1.7.1'
      when /sqlite3/
        gem 'sqlite3', '~> 2.10.2'
      when /sqlserver/
        gem 'tiny_tds', '~> 3.4'
        gem 'activerecord-sqlserver-adapter', '~> 8.1.2'
      else
        warn("Unknown database adapter `#{adapter}` found in config/database.yml, use Gemfile.local to load your own database gems")
      end
    end
  else
    warn("No adapter found in config/database.yml, please configure it first")
  end
else
  warn("Please configure your config/database.yml first")
end

group :development, :test do
  gem 'debug'
end

group :development do
  gem 'listen', '~> 3.3'
  gem 'yard', require: false
  gem 'svg_sprite', require: false
  gem 'bullet'
end

group :test do
  gem "rails-dom-testing", '>= 2.3.0'
  gem 'mocha', '>= 2.0.1'
  gem 'simplecov', '~> 1.3.2', :require => false
  gem "ffi", platforms: [:mingw, :x64_mingw, :mswin]
  # For running system tests
  gem 'puma'
  gem "capybara", ">= 3.39"
  gem 'selenium-webdriver', '>= 4.11.0'
  # RuboCop
  gem 'rubocop', '~> 1.93.0', require: false
  gem 'rubocop-performance', '~> 1.27.0', require: false
  gem 'rubocop-rails', '~> 2.38.0', require: false
  gem 'bundle-audit', require: false
  # for testing oauth provider capabilities
  gem 'oauth2'
  gem 'webrick'
end

local_gemfile = File.join(File.dirname(__FILE__), "Gemfile.local")
if File.exist?(local_gemfile)
  eval_gemfile local_gemfile
end

# Load plugins' Gemfiles
Dir.glob File.expand_path("../plugins/*/{Gemfile,PluginGemfile}", __FILE__) do |file|
  eval_gemfile file
end
