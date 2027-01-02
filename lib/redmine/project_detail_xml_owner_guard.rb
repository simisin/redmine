# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/projects_xml_owner_guard'

module Redmine
  module ProjectDetailXmlOwnerGuard
    SOURCE_SHA256 = {
      'Gemfile' => 'b3ffbf6a2c87623e82fce90be17448ba7ff44e44ff78a8af586ee6aa45f23fe0', # gitleaks:allow -- public source SHA-256
      'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7', # gitleaks:allow -- public source SHA-256
      'app/controllers/projects_controller.rb' => '3ced76a29bf3bf34c6c4727b2bdedfc4d4c638e4e73bd95386caf7503d2a2a5d', # gitleaks:allow -- public source SHA-256
      'app/controllers/trackers_controller.rb' => '5b1ae4554903acb34f9945540622c64da3d5bfef91333ebad98ea91bc87e20b2', # gitleaks:allow -- public source SHA-256
      'app/helpers/application_helper.rb' => '46d0656476f8373d51f0fb5162a18790e7ae21fd8d9ce5b16fa14574e6a24947', # gitleaks:allow -- public source SHA-256
      'app/helpers/custom_fields_helper.rb' => '30d135fe40ed69d9a04373c2f40942b2db9537cdbd96fef65adc4d82ebe88a02', # gitleaks:allow -- public source SHA-256
      'app/helpers/projects_helper.rb' => '1941fa6b9c2673152e28557c4c0297bd72cb82c572b8b68420a168711706a184', # gitleaks:allow -- public source SHA-256
      'app/helpers/queries_helper.rb' => '7b9f975b8f4ce8fdc0cf3a143f34cae09ffb25d7d469a1c3026df452118151a7', # gitleaks:allow -- public source SHA-256
      'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d', # gitleaks:allow -- public source SHA-256
      'app/models/custom_field.rb' => '60aeb1375d67480aac3b94561aba2bb0148a89b9aacde4ac0305878909963052', # gitleaks:allow -- public source SHA-256
      'app/models/custom_field_value.rb' => 'bd6741c96d447f92c3ea1f76cc6f7dbb46f6649bf3853b85bd23e140c241b63c', # gitleaks:allow -- public source SHA-256
      'app/models/custom_value.rb' => 'd49cd3cce5a9311a12d075cacd3fef970f6efae0220996173126974470faeff0', # gitleaks:allow -- public source SHA-256
      'app/models/enabled_module.rb' => '44251488b8dff9c0ed134116a344c14dfdfd0f142c5c67d84646743549365092', # gitleaks:allow -- public source SHA-256
      'app/models/group.rb' => '385334d51239e2c52a505ebf0a9298ca3273e3fdd81f48d23f2f5dbe2bff70ba', # gitleaks:allow -- public source SHA-256
      'app/models/group_anonymous.rb' => '6c92380eacb24fb386df5b36997ee2f45b44fffba773b0ea3f7c1d976d117e7f', # gitleaks:allow -- public source SHA-256
      'app/models/group_builtin.rb' => 'fc0948d67fd71bc24b44801c31b470c606c5d841bb0808b903ed5eb37d44edc1', # gitleaks:allow -- public source SHA-256
      'app/models/group_non_member.rb' => '51ad3ba8b55a36c6095db9293f706009df023a59397116e85bd16e25422a062a', # gitleaks:allow -- public source SHA-256
      'app/models/issue_status.rb' => '14990adb7b02b091117f3121f5948092bf95ebb625101da2fbe7e1ede1f9ec08', # gitleaks:allow -- public source SHA-256
      'app/models/member.rb' => '5b4edfd648b05d9e9ac3b106119dbc91bd88998b648cc0ebf10a82f974722452', # gitleaks:allow -- public source SHA-256
      'app/models/member_role.rb' => '6b64da7b42b676a040602590e28bcaf238f6784d656b7be722a6c05a65c990a6', # gitleaks:allow -- public source SHA-256
      'app/models/principal.rb' => '10ac0cae5e0240e949eb075f762fec811944cf806c18a669feb18cb47645ba1f', # gitleaks:allow -- public source SHA-256
      'app/models/project.rb' => '0a75d07b23a91abe8b32ef12c0cd2e02be62b5b1defb150e383161913120441d', # gitleaks:allow -- public source SHA-256
      'app/models/project_admin_query.rb' => '70545ca6a4dd012a3dd1a66ca4a8412298e416c62864d963dd393f1b77b73725', # gitleaks:allow -- public source SHA-256
      'app/models/project_custom_field.rb' => '795ea01685070f6986d84d975b23a026a1ddec8f408717c5dc3766d4c792367b', # gitleaks:allow -- public source SHA-256
      'app/models/project_query.rb' => '084ffa6373e9af4a3639ac6e4263212cedb6d8be5c0dfdad73d90485f38f25c2', # gitleaks:allow -- public source SHA-256
      'app/models/query.rb' => 'bba4df3816545de860d925aaf7b171797f6db64656807a8ec07d98888ad0b41a', # gitleaks:allow -- public source SHA-256
      'app/models/role.rb' => '2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb', # gitleaks:allow -- public source SHA-256
      'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2', # gitleaks:allow -- public source SHA-256
      'app/models/tracker.rb' => '9fa3fcab4a71af532914f65af964a98d5129b85e703bc4730354db86ee6e104f', # gitleaks:allow -- public source SHA-256
      'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1', # gitleaks:allow -- public source SHA-256
      'app/models/user_preference.rb' => '6f484115c4e17783987dab4e0742bd3b6fc10ea85dabc667cf5b55801b78b831', # gitleaks:allow -- public source SHA-256
      'app/models/version.rb' => '6b636b84a82447434b3b5ec149eefa08a774c6a1973d1f2ffbeb6656131177bf', # gitleaks:allow -- public source SHA-256
      'app/views/projects/index.api.rsb' => '4f1acc81383ad690a5ceb1ef79814537e93523afed77ad9c83454280a0966379', # gitleaks:allow -- public source SHA-256
      'app/views/projects/show.api.rsb' => 'b9cff1f02825a4765cb2d338f7f024207ba25d75d467a47f24a77ab340ebaa03', # gitleaks:allow -- public source SHA-256
      'app/views/trackers/index.api.rsb' => '02fdb4f0f890d19b8ad64113fdda06884d4f8158b5e5b0fba8e2d5f28d254fbc', # gitleaks:allow -- public source SHA-256
      'config/application.rb' => '6cdc7384c24f20230c56fd9333fb0b632dffda279939a788c8fb24cc0e403288', # gitleaks:allow -- public source SHA-256
      'config/initializers/30-redmine.rb' => '582e77116b221708857c7af34db93fe097c46ba6d1cafa7030d2b64ef190d40d', # gitleaks:allow -- public source SHA-256
      'config/routes.rb' => '345f9869e4307b5766cd63e8c71b2b2c7f2c317ba04e9c81e557432478a85709', # gitleaks:allow -- public source SHA-256
      'config/settings.yml' => '3dcd873378ca5eef3aa83129465c5e3683d05d57b0c26ecfcc442dd814e970f3', # gitleaks:allow -- public source SHA-256
      'lib/plugins/acts_as_customizable/init.rb' => '7d8489161d97917c189e10eda0b3cf9ab2984192165fde171fdd83f1f60a32f4', # gitleaks:allow -- public source SHA-256
      'lib/plugins/acts_as_customizable/lib/acts_as_customizable.rb' => 'ccf990a00649e91a45943af9dd6a4676b10c50fcfe7bdeace9b61bbea42fed41', # gitleaks:allow -- public source SHA-256
      'lib/redmine/access_control.rb' => 'e78f72d6ae388a056d2820ee6e87519748099894d319f6248193a061f6a3a531', # gitleaks:allow -- public source SHA-256
      'lib/redmine/git_host/body_gate.rb' => 'fe3a549c66ab64574175869a62404bf57c9c5671f8f84e11968072a1fac8b243', # gitleaks:allow -- public source SHA-256
      'lib/redmine/git_host/trusted_ingress.rb' => '03238aa7f64a6d29ca22f3f8a821f2e39198e23e64b2dd5be952ca7cfb3a9e64', # gitleaks:allow -- public source SHA-256
      'lib/redmine/plugin.rb' => '72445250fc4dd92761d783d815047755192a5c99f2602628caaed666d204fee4', # gitleaks:allow -- public source SHA-256
      'lib/redmine/plugin_loader.rb' => '2985dd12a247836c7f33fe486441cf6716f0cf07c0d8f2c7d993ef2d25699ac2', # gitleaks:allow -- public source SHA-256
      'lib/redmine/preparation.rb' => '3f47ea2cd281012d8351c88537bebb76650e9f7db400b8cd56526edae10a389c', # gitleaks:allow -- public source SHA-256
      'lib/redmine/project_jump_box.rb' => 'e5dc6e7dfe44954d4e6d949bb3055c470bc47a5dc141093bd81cf1445c7ad0f9', # gitleaks:allow -- public source SHA-256
      'lib/redmine/projects_xml_owner_guard.rb' => '41cf284671837182efb1b5dfec01df0bdf406d283cb8cce07a397a692c18a83f', # gitleaks:allow -- public source SHA-256
      'lib/redmine/sudo_mode.rb' => '67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21', # gitleaks:allow -- public source SHA-256
      'lib/redmine/tracker_xml_owner_guard.rb' => '1855e77d20e6fdc75d3797a5d607bdad6a8f6f8e32a0a682ad18635f1acf7200', # gitleaks:allow -- public source SHA-256
      'lib/redmine/views/api_template_handler.rb' => '845549c27cf86acc68f0b8bdde7282e7a68a1e11fcb6baa77e21b506c213fbbc', # gitleaks:allow -- public source SHA-256
      'lib/redmine/views/builders.rb' => '7df3dd257f0c5ecdb2af6edcd14e9dff56945bb4e84bc8a1edb266786d53fe97', # gitleaks:allow -- public source SHA-256
      'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b', # gitleaks:allow -- public source SHA-256
      'lib/redmine/views/builders/xml.rb' => 'a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273', # gitleaks:allow -- public source SHA-256
      'python_tests/test_python_front_controller.py' => '429cf0a23d56b0d6cd74b20be7f878cbf2b4b0fd8a72c6b40dcc6f28b98acc61', # gitleaks:allow -- public source SHA-256
      'python_tests/test_python_project_route.py' => '64a15850948aedb1e98e150e03f92aa2719034cbdf98f96edf5f8186ea042386', # gitleaks:allow -- public source SHA-256
      'python_tests/test_python_projects_index_route.py' => '4b4c8dc208edb317917a58c264aa228c471706742bb4f409a5b6e8ceef079499', # gitleaks:allow -- public source SHA-256
      'python_tests/test_python_projects_xml_route.py' => 'a068608c6a99b44a1c278845d64329b6902a56b1387f2adc4e2bf73fa1c81a3c', # gitleaks:allow -- public source SHA-256
      'requirements-python-front-controller.txt' => 'fe2a5f9ba6f9faa2479f79407d46077f59c4957f6a1e49158553ac54bd604b70', # gitleaks:allow -- public source SHA-256
      'test/integration/api_test/projects_test.rb' => 'c43c75d4d51c4e2a63bdbb3667a72cd148aba9cd377fb9453d6aafd32447a566', # gitleaks:allow -- public source SHA-256
      'test/integration/api_test/python_project_route_test.rb' => '98d2896d4890aeed5d9acc3ba9159ddcee3f2e58cd70e422c9677e104aa64061', # gitleaks:allow -- public source SHA-256
      'test/integration/api_test/python_projects_index_route_test.rb' => 'ade5164d62ff6f737deb32da8a988657ab8364598a13327d7c07c7041cd3e857', # gitleaks:allow -- public source SHA-256
      'test/integration/api_test/python_projects_xml_route_test.rb' => 'b7003caa78e37aaf9cecf04188854f75ff5c58963b0fc0aacced02700c61e37e', # gitleaks:allow -- public source SHA-256
      'tools/python_front_controller.py' => 'f939b65c93120a326f4cc373d4500eda538fcb08b500c385ef27bbeca26c1e13', # gitleaks:allow -- public source SHA-256
      'tools/python_puma_transport.py' => 'e3bfd37f7a7ad1b7226836030201ba6c67ec36cee905225af8676386c8d549a4', # gitleaks:allow -- public source SHA-256
      'tools/python_project_detail_xml_route.py' => 'fda9c6f7ed23e4400aa70084d224bd100a64f31eb35b3697886d6eafb0160628', # gitleaks:allow -- public source SHA-256
      'tools/python_project_route.py' => 'fc8515f9944e54546bd9f802c6150a3042f189b55df591d095f2ad9ce7a4c5c3', # gitleaks:allow -- public source SHA-256
      'tools/python_projects_index_route.py' => 'e4a7c66e5f87acf53c3dcd29fee25bf96eb6fe7ade6e8957034eef8a15fc951c', # gitleaks:allow -- public source SHA-256
      'tools/python_projects_xml_route.py' => 'af034c674d1af6dc75787579dfa6fb40cdb1ce20a2896a0839655c7004715ee6', # gitleaks:allow -- public source SHA-256
    }.freeze
    # rubocop:disable Layout/LineLength
    GEM_SOURCE_SHA256 = {
      ['actionpack', '8.1.4.1', 'lib/abstract_controller/base.rb'] => '375bc049e582928b77900860c82438306573855292a9a5a59f9801fca131680f', # gitleaks:allow -- public source SHA-256
      ['actionpack', '8.1.4.1', 'lib/abstract_controller/callbacks.rb'] => '618d391e797c8eda595353c72d192078399c50155f3117953d0583833ccc41ad', # gitleaks:allow -- public source SHA-256
      ['actionpack', '8.1.4.1', 'lib/action_controller/metal/instrumentation.rb'] => 'f0c6140101ae81fbd90663c4a639183a816e89be618611816990a6378adaf99a', # gitleaks:allow -- public source SHA-256
      ['actionpack', '8.1.4.1', 'lib/action_controller/metal/params_wrapper.rb'] => 'd8047fc03be91b3f65045c9fee5685fec59a2d9bee14739790989d133eb6c1a2', # gitleaks:allow -- public source SHA-256
      ['actionpack', '8.1.4.1', 'lib/action_controller/metal/rendering.rb'] => '0990485945157fc899b5b96baeefdccb4f43413f20cf204a7f306bc70979f2de', # gitleaks:allow -- public source SHA-256
      ['actionpack', '8.1.4.1', 'lib/action_controller/metal/rescue.rb'] => '2074eeb3e9dd13a667ee631c6287aed86e3a323f49a7f947a3e7b9b3d4acf42c', # gitleaks:allow -- public source SHA-256
      ['activemodel', '8.1.4.1', 'lib/active_model/attribute_methods.rb'] => '727915ea8a05e84ebbefd5be1864eb3accc26f8a64698ca197d4c7833120ace0', # gitleaks:allow -- public source SHA-256
      ['activerecord', '8.1.4.1', 'lib/active_record/associations/association.rb'] => '6ec210a4732532a7d1e09341bf9bfae58f9c0101d94df83dbb92c1edf9f65918', # gitleaks:allow -- public source SHA-256
      ['activerecord', '8.1.4.1', 'lib/active_record/associations/belongs_to_association.rb'] => 'a217b081062ba9b698714d29d2ee7d21739d133a6eb3d2fecfd4f92da75b70d5', # gitleaks:allow -- public source SHA-256
      ['activerecord', '8.1.4.1', 'lib/active_record/associations/builder/association.rb'] => 'dc6ac6d3439dca86efcb3aaf11ed5bf6c05a2df6cbe5c29ec9cd81b83e6a7b84', # gitleaks:allow -- public source SHA-256
      ['activerecord', '8.1.4.1', 'lib/active_record/associations/builder/belongs_to.rb'] => '9b6b6ef8171466aeff443333a7d2d5369502ee7ef4cd68fd9c8c83e773c9819e', # gitleaks:allow -- public source SHA-256
      ['activerecord', '8.1.4.1', 'lib/active_record/associations/singular_association.rb'] => '412000fdcc69c30c776196fd3732fa67aad07779675adce98692e37bf03344b8', # gitleaks:allow -- public source SHA-256
      ['activerecord', '8.1.4.1', 'lib/active_record/attribute_methods/primary_key.rb'] => 'd3d1327011e67006226e781a8be4fb3d0546424e904945aedfb5e0c8078e7f67', # gitleaks:allow -- public source SHA-256
      ['activerecord', '8.1.4.1', 'lib/active_record/attribute_methods/query.rb'] => 'b1a787c00a290cf66478768ead81032afde78194467014aba673f05b7cc5bbee', # gitleaks:allow -- public source SHA-256
      ['activerecord', '8.1.4.1', 'lib/active_record/querying.rb'] => '1b04b14115fd59910be8bd3ac817535eb232dcb75c64b649591c49f089d1a604', # gitleaks:allow -- public source SHA-256
      ['activerecord', '8.1.4.1', 'lib/active_record/railties/controller_runtime.rb'] => '6c903573152714144583fe5a28fdfec1e6fe7daca0f48bb61a82baaf5f4f0724', # gitleaks:allow -- public source SHA-256
      ['activerecord', '8.1.4.1', 'lib/active_record/relation.rb'] => '27d13a660dc156078b3307294151dcd7b1065518ac2a06fb7e424cc31983e750', # gitleaks:allow -- public source SHA-256
      ['activerecord', '8.1.4.1', 'lib/active_record/relation/finder_methods.rb'] => 'e9abb4763947367662c0bd9ddeb0b496f4a1f738ac8d50370f95af33109526f0', # gitleaks:allow -- public source SHA-256
      ['activerecord', '8.1.4.1', 'lib/active_record/scoping/named.rb'] => '51e212ad2df59ce030e1e7611d01d349e13fe2c367b0b2c9dea518009a9471b2', # gitleaks:allow -- public source SHA-256
      ['activesupport', '8.1.4.1', 'lib/active_support/callbacks.rb'] => '38f01e0ad0d5a841bef268b75ff0c943219be73e07eb3db51edd3e8a57b064e5', # gitleaks:allow -- public source SHA-256
      ['activesupport', '8.1.4.1', 'lib/active_support/core_ext/string/inflections.rb'] => 'a268ec6e21c007b775f1cc9c9a28d219e3ea3987e84963c791038b9bbe3dd283', # gitleaks:allow -- public source SHA-256
      ['activesupport', '8.1.4.1', 'lib/active_support/inflector/methods.rb'] => '5d18bda3d601d773b1e281f4fd8f3b9f158b2eb52783efc7024b2afb82b2f3c6', # gitleaks:allow -- public source SHA-256
      ['builder', '3.3.0', 'lib/builder/xchar.rb'] => '7b0b25c8e5ea4177984afb14e9b821687760b74078b0165f7ed30c65bd02d9fc', # gitleaks:allow -- public source SHA-256
      ['builder', '3.3.0', 'lib/builder/xmlbase.rb'] => '2cea1cc311a12a4e4e0d06e384d47703ee3dd5f5c18685ff9e6ffafd4f680567', # gitleaks:allow -- public source SHA-256
      ['builder', '3.3.0', 'lib/builder/xmlmarkup.rb'] => 'a35514046456661d618a9595ae36f13ee451ac68b07ba862b5ef1b96410a3aee', # gitleaks:allow -- public source SHA-256
      ['rack', '3.2.9', 'lib/rack/conditional_get.rb'] => 'c6f275795b780a8f18c753b91722f4ed2876a359598b0d14ddc640dd4a1bf1a4', # gitleaks:allow -- public source SHA-256
      ['rack', '3.2.9', 'lib/rack/content_length.rb'] => '3c60e3d13da315acf2a2c575d4823c29278255fac9df97c738d7a8a741fff042', # gitleaks:allow -- public source SHA-256
      ['rack', '3.2.9', 'lib/rack/etag.rb'] => '10c8723fc6ba62aa36de744528b327603ef8f329ed5acf87cd96b5a62bb00937', # gitleaks:allow -- public source SHA-256
      ['rack', '3.2.9', 'lib/rack/head.rb'] => 'de722968f132af7729e6ad5781cca21a54783d7b688cc874cce7549c6afc609f', # gitleaks:allow -- public source SHA-256
    }.freeze
    # rubocop:enable Layout/LineLength
    EXPECTED_CALLBACKS = [
      ['before', 'guard_python_project_detail_xml_builtins', [['AbstractController::Callbacks::ActionFilter', ['guard_python_project_detail_xml_builtins'], 'only', ['show']]], []],
      ['around', 'track_python_project_detail_xml_sql', [['AbstractController::Callbacks::ActionFilter', ['track_python_project_detail_xml_sql'], 'only', ['show']]], []],
      ['around', 'track_python_projects_xml_sql', [['AbstractController::Callbacks::ActionFilter', ['track_python_projects_xml_sql'], 'only', ['index']]], []],
      ['before', 'guard_python_projects_xml_builtins', [['AbstractController::Callbacks::ActionFilter', ['guard_python_projects_xml_builtins'], 'only', ['index']]], []],
      ['around', 'track_python_projects_index_sql', [], []],
      ['before', 'guard_python_projects_index_builtins', [], []],
      ['before', 'guard_wiki_extensions_emoticon', [], []],
      ['around', 'track_python_users_detail_sql', [], []],
      ['before', 'guard_python_users_detail_builtins', [], []],
      ['around', 'track_python_empty_search_sql', [], []],
      ['around', 'track_python_queries_index_sql', [], []],
      ['before', 'guard_python_queries_index_builtins', [], []],
      ['before', 'verify_authenticity_token', [], []],
      ['after', 'verify_same_origin_request', [], []],
      ['before', 'api_session', [], []],
      ['before', 'session_expiration', [], []],
      ['before', 'user_setup', [], []],
      ['before', 'check_if_login_required', [], []],
      ['before', 'set_localization', [], []],
      ['before', 'check_password_change', [], []],
      ['before', 'check_twofa_activation', [], []],
      ['after', 'record_project_usage', [], []],
      ['around', 'sudo_mode', [], []],
      ['before', 'find_project', [], [['AbstractController::Callbacks::ActionFilter', ['find_project'], 'except', ['autocomplete', 'bulk_destroy', 'copy', 'create', 'index', 'list', 'new']]]],
      ['before', 'authorize', [],
       [['AbstractController::Callbacks::ActionFilter', ['authorize'], 'except', ['archive', 'autocomplete', 'bulk_destroy', 'copy', 'create', 'destroy', 'index', 'list', 'new', 'unarchive']]]],
      ['before', 'authorize_global', [['AbstractController::Callbacks::ActionFilter', ['authorize_global'], 'only', ['create', 'new']]], []],
      ['before', 'require_admin', [['AbstractController::Callbacks::ActionFilter', ['require_admin'], 'only', ['archive', 'bulk_destroy', 'copy', 'unarchive']]], []],
      ['before', 'Redmine::SudoMode::Controller::SudoRequestFilter',
       [['AbstractController::Callbacks::ActionFilter', ['Redmine::SudoMode::Controller::SudoRequestFilter'], 'only', ['bulk_destroy', 'destroy']]], []],
    ].freeze

    def self.current?(controller)
      return false unless controller.instance_of?(ProjectsController) &&
                          Redmine::ProjectsXmlOwnerGuard.current?(controller)
      return false unless SOURCE_SHA256.all? do |path, digest|
        Digest::SHA256.file(Rails.root.join(path)).hexdigest == digest
      end
      return false unless GEM_SOURCE_SHA256.all? do |(name, version, path), digest|
        spec = Gem.loaded_specs[name]
        spec && spec.version.to_s == version &&
          Digest::SHA256.file(File.join(spec.full_gem_path, path)).hexdigest == digest
      end

      callbacks = controller.class._process_action_callbacks.map do |callback|
        conditions = [:@if, :@unless].map do |ivar|
          callback.instance_variable_get(ivar).map do |condition|
            return false unless condition.instance_of?(AbstractController::Callbacks::ActionFilter)

            [condition.class.to_s,
             condition.instance_variable_get(:@filters).map do |item|
               item.is_a?(Symbol) ? item.to_s : item.class.to_s
             end,
             condition.instance_variable_get(:@conditional_key).to_s,
             condition.instance_variable_get(:@actions).to_a.sort]
          end
        end
        [callback.kind.to_s,
         callback.filter.is_a?(Symbol) ? callback.filter.to_s : callback.filter.class.to_s,
         *conditions]
      end
      return false unless callbacks == EXPECTED_CALLBACKS && controller.action_name == 'show' &&
                          !Redmine::SudoMode.was_used?

      repo = ->(path) {Rails.root.join(path).to_s}
      gem = ->(name, path) {File.join(Gem.loaded_specs.fetch(name).full_gem_path, path)}
      methods = [
        [ProjectsController, :show, ProjectsController, repo.call('app/controllers/projects_controller.rb')],
      ]
      [:project_detail_xml_marked?, :track_python_project_detail_xml_sql,
       :guard_python_project_detail_xml_builtins, :python_project_detail_xml_preflight?].each do |name|
        methods << [ProjectsController, name, ProjectsController,
                    repo.call('app/controllers/projects_controller.rb')]
      end
      {
        ApplicationController => [:find_project, :authorize, :record_project_usage, :user_setup,
                                  :api_session, :check_if_login_required],
        Project => [:visible?, :active?, :visible_custom_field_values],
        AnonymousUser => [:logged?, :admin, :builtin_role, :member_of?],
        User => [:admin?, :allowed_to?, :roles_for_project, :project_ids_by_role],
        Role => [:allowed_to?],
        Redmine::ProjectJumpBox => [:project_used],
        ProjectsHelper => [:render_api_includes],
        CustomFieldsHelper => [:render_api_custom_values],
      }.each do |klass, names|
        path = case klass.to_s
               when 'ApplicationController' then 'app/controllers/application_controller.rb'
               when 'Redmine::ProjectJumpBox' then 'lib/redmine/project_jump_box.rb'
               when 'ProjectsHelper' then 'app/helpers/projects_helper.rb'
               when 'CustomFieldsHelper' then 'app/helpers/custom_fields_helper.rb'
               else "app/models/#{klass.to_s.underscore}.rb"
               end
        names.each {|name| methods << [klass, name, klass, repo.call(path)]}
      end
      [:custom_field_values, :available_custom_fields].each do |name|
        methods << [Project, name, Redmine::Acts::Customizable::InstanceMethods,
                    repo.call('lib/plugins/acts_as_customizable/lib/acts_as_customizable.rb')]
      end
      methods << [ProjectCustomField, :visible_by?, ProjectCustomField,
                  repo.call('app/models/project_custom_field.rb')]
      [:parent, :default_version, :default_assigned_to].each do |name|
        methods << [Project, name, Project.const_get(:GeneratedAssociationMethods, false),
                    gem.call('activerecord', 'lib/active_record/associations/builder/association.rb')]
      end
      [:name, :identifier, :description, :homepage, :status, :is_public?,
       :inherit_members?, :created_on, :updated_on, :parent_id,
       :default_version_id, :default_assigned_to_id].each do |name|
        methods << [Project, name, Project.const_get(:GeneratedAttributeMethods, false),
                    gem.call('activemodel', 'lib/active_model/attribute_methods.rb')]
      end
      methods.push([Project, :id, ActiveRecord::AttributeMethods::PrimaryKey,
                    gem.call('activerecord', 'lib/active_record/attribute_methods/primary_key.rb')],
                   [ActiveRecord::Associations::SingularAssociation, :reader,
                    ActiveRecord::Associations::SingularAssociation,
                    gem.call('activerecord', 'lib/active_record/associations/singular_association.rb')],
                   [ActiveRecord::Relation, :exists?, ActiveRecord::FinderMethods,
                    gem.call('activerecord', 'lib/active_record/relation/finder_methods.rb')],
                   [ProjectsController, :run_callbacks, ActiveSupport::Callbacks,
                    gem.call('activesupport', 'lib/active_support/callbacks.rb')])
      return false unless methods.all? do |klass, name, owner, file|
        method = klass.instance_method(name)
        method.owner == owner && method.source_location&.first == file
      end

      project = controller.instance_variable_get(:@project)
      return false unless project.instance_of?(Project)

      {
        controller => [:show, :python_project_detail_xml_preflight?, :find_project,
                       :authorize, :record_project_usage],
        project => [:visible?, :active?, :visible_custom_field_values,
                    :custom_field_values, :available_custom_fields,
                    :parent, :default_version, :default_assigned_to],
        User.current => [:logged?, :admin?, :builtin_role, :allowed_to?],
      }.each do |receiver, names|
        return false unless names.all? do |name|
          actual = receiver.method(name)
          expected = receiver.class.instance_method(name)
          actual.owner == expected.owner && actual.source_location == expected.source_location
        end
      end
      current = User.method(:current)
      return false unless current.owner == User.singleton_class &&
                          current.source_location&.first == repo.call('app/models/user.rb')
      return false unless [ProjectCustomField, CustomValue].all? do |klass|
        method = klass.method(:exists?)
        method.owner == ActiveRecord::Querying &&
          method.source_location&.first == gem.call('activerecord', 'lib/active_record/querying.rb')
      end
      return false unless ProjectsController.method(:set_callback).owner ==
                          ActiveSupport::Callbacks::ClassMethods &&
                          ProjectsController.method(:set_callback).source_location&.first ==
                            gem.call('activesupport', 'lib/active_support/callbacks.rb')

      [:before, :after, :match?].each do |name|
        method = AbstractController::Callbacks::ActionFilter.instance_method(name)
        return false unless method.owner == AbstractController::Callbacks::ActionFilter &&
                            method.source_location&.first ==
                              gem.call('actionpack', 'lib/abstract_controller/callbacks.rb')
      end
      expected_chain = [
        [ActiveRecord::Railties::ControllerRuntime, 'activerecord',
         'lib/active_record/railties/controller_runtime.rb'],
        [ActionController::ParamsWrapper, 'actionpack', 'lib/action_controller/metal/params_wrapper.rb'],
        [ActionController::Instrumentation, 'actionpack', 'lib/action_controller/metal/instrumentation.rb'],
        [ActionController::Rescue, 'actionpack', 'lib/action_controller/metal/rescue.rb'],
        [AbstractController::Callbacks, 'actionpack', 'lib/abstract_controller/callbacks.rb'],
        [ActionController::Rendering, 'actionpack', 'lib/action_controller/metal/rendering.rb'],
        [AbstractController::Base, 'actionpack', 'lib/abstract_controller/base.rb'],
      ]
      method = ProjectsController.instance_method(:process_action)
      return false unless expected_chain.all? do |owner, gem_name, path|
        valid = method && method.owner == owner &&
                method.source_location&.first == gem.call(gem_name, path)
        method = method&.super_method
        valid
      end && method.nil?
      return false unless Project.reflect_on_association(:parent)&.macro == :belongs_to &&
                          Project.reflect_on_association(:default_version)&.macro == :belongs_to &&
                          Project.reflect_on_association(:default_assigned_to)&.macro == :belongs_to

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.project do
        sample.id(101)
        sample.name('日本語 & <Project> Ω')
        sample.identifier('alpha')
        sample.description(nil)
        sample.homepage('')
        sample.status(1)
        sample.is_public(true)
        sample.inherit_members(false)
        sample.created_on(Time.utc(2024, 1, 2, 3, 4, 5))
        sample.updated_on(nil)
      end
      sample.output ==
        '<?xml version="1.0" encoding="UTF-8"?><project><id>101</id>' \
        '<name>日本語 &amp; &lt;Project&gt; Ω</name><identifier>alpha</identifier>' \
        '<description/><homepage></homepage><status>1</status>' \
        '<is_public>true</is_public><inherit_members>false</inherit_members>' \
        '<created_on>2024-01-02T03:04:05Z</created_on><updated_on/></project>'
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError
      false
    end
  end
end
