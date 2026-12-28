# frozen_string_literal: true

# Exercise a disposable local gateway started by test_roundtrip.py. Never use
# a remote URL, real credentials, or write request/response contents to reports.
require 'json'
require 'net/http'
require 'uri'
require 'fileutils'

class Acceptance
  def initialize(port, admin)
    @http = Net::HTTP.new('127.0.0.1', port, nil)
    @http.open_timeout = 3
    @http.read_timeout = 15
    @admin = admin
    @checks = []
  end

  def check(label, ok)
    @checks << { name: label, passed: ok }
    raise "Failed check: #{label}" unless ok
  end

  def get(path, owner: false)
    request = Net::HTTP::Get.new(path)
    request['Host'] = 'localhost:18765'
    request.basic_auth('admin', @admin) if owner
    @http.request(request)
  end

  def run
    health = get('/health')
    check('Gateway version', health.code == '200' && health['x-app-version'] == JSON.parse(health.body)['version'])
    %w[namespaces tokens providers audit exports].each do |route|
      check("Owner-only #{route}", get("/api/#{route}").code == '401')
    end
    check('Engine ready', JSON.parse(get('/api/status', owner: true).body)['ready'] == true)
    directory = JSON.parse(get('/api/namespaces', owner: true).body)['namespaces']
    check('Historical namespaces', %w[work copy].all? { |ns| directory.any? { |row| row['id'] == ns && row['count'] == 1 } })
    tokens = JSON.parse(get('/api/tokens', owner: true).body)['tokens']
    check('Token secrets omitted', tokens.any? && tokens.none? { |t| t.key?('secret') || t.key?('digest') })
    snapshot = JSON.parse(get('/api/export?all=1&format=json', owner: true).body)
    check('All namespaces', snapshot['memories'].map { |m| m['namespace'] }.sort == %w[copy work])
    check('Audit available', JSON.parse(get('/api/audit', owner: true).body)['events'].any?)
  end

  def report(directory)
    FileUtils.mkdir_p(directory, mode: 0o700)
    json = JSON.pretty_generate({ checks: @checks, passed: @checks.count { |c| c[:passed] } })
    markdown = ['# MuseRecall HTTP acceptance', ''] + @checks.map { |c| "- [#{c[:passed] ? 'x' : ' '}] #{c[:name]}" }
    File.write(File.join(directory, 'acceptance.json'), json + "\n")
    File.write(File.join(directory, 'acceptance.md'), markdown.join("\n") + "\n")
  end
end

if $PROGRAM_NAME == __FILE__
  test = Acceptance.new(Integer(ARGV.fetch(0)), ENV.fetch('RECALL_FIXTURE_ADMIN'))
  begin
    test.run
  ensure
    test.report(ARGV.fetch(1))
  end
end
