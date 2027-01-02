# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/views/builders/xml'

module Redmine
  module NewsDetailXmlOwnerGuard
    # rubocop:disable Layout/LineLength
    SOURCE_SHA256 = {
      "lib/plugins/acts_as_attachable/init.rb" => "e1430aa53a3a3e438fd0c9da61d7d508cf5189931d8898588ff980fb7b957858", # gitleaks:allow -- public source SHA-256
      "lib/plugins/acts_as_attachable/lib/acts_as_attachable.rb" => "f6374b5add51975cd72f15c62397baad3264f797cd225c7ec96890923ea5654f", # gitleaks:allow -- public source SHA-256
      "Gemfile" => "b3ffbf6a2c87623e82fce90be17448ba7ff44e44ff78a8af586ee6aa45f23fe0", # gitleaks:allow -- public source SHA-256
      "app/controllers/application_controller.rb" => "fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7", # gitleaks:allow -- public source SHA-256
      "app/controllers/news_controller.rb" => "a91721496e235ed2d71b1a6850cd5232ce1964330edce7cfd91de878a8adf78d", # gitleaks:allow -- public source SHA-256
      "app/controllers/projects_controller.rb" => "3ced76a29bf3bf34c6c4727b2bdedfc4d4c638e4e73bd95386caf7503d2a2a5d", # gitleaks:allow -- public source SHA-256
      "app/helpers/application_helper.rb" => "46d0656476f8373d51f0fb5162a18790e7ae21fd8d9ce5b16fa14574e6a24947", # gitleaks:allow -- public source SHA-256
      "app/helpers/attachments_helper.rb" => "efe0195094bf223c05c8c50f4e8723b6f60d1dccf6944f253b93ec44b58ebdbb", # gitleaks:allow -- public source SHA-256
      "app/models/anonymous_user.rb" => "59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d", # gitleaks:allow -- public source SHA-256
      "app/models/attachment.rb" => "165c4b3e946fecc49948394c4265a0615494b7cc27dace34f10da2b05a9c39fe", # gitleaks:allow -- public source SHA-256
      "app/models/comment.rb" => "665eac97bb4e2c72417c1d3804d0b46f10f2b46114095bac4a9c6b0f27d104ac", # gitleaks:allow -- public source SHA-256
      "app/models/enabled_module.rb" => "44251488b8dff9c0ed134116a344c14dfdfd0f142c5c67d84646743549365092", # gitleaks:allow -- public source SHA-256
      "app/models/group.rb" => "385334d51239e2c52a505ebf0a9298ca3273e3fdd81f48d23f2f5dbe2bff70ba", # gitleaks:allow -- public source SHA-256
      "app/models/group_anonymous.rb" => "6c92380eacb24fb386df5b36997ee2f45b44fffba773b0ea3f7c1d976d117e7f", # gitleaks:allow -- public source SHA-256
      "app/models/group_builtin.rb" => "fc0948d67fd71bc24b44801c31b470c606c5d841bb0808b903ed5eb37d44edc1", # gitleaks:allow -- public source SHA-256
      "app/models/member.rb" => "5b4edfd648b05d9e9ac3b106119dbc91bd88998b648cc0ebf10a82f974722452", # gitleaks:allow -- public source SHA-256
      "app/models/member_role.rb" => "6b64da7b42b676a040602590e28bcaf238f6784d656b7be722a6c05a65c990a6", # gitleaks:allow -- public source SHA-256
      "app/models/news.rb" => "ebf3c5c6d68428d9f07b06845dc2c543cd60363cce05b4c252be88740c3c827c", # gitleaks:allow -- public source SHA-256
      "app/models/principal.rb" => "10ac0cae5e0240e949eb075f762fec811944cf806c18a669feb18cb47645ba1f", # gitleaks:allow -- public source SHA-256
      "app/models/project.rb" => "0a75d07b23a91abe8b32ef12c0cd2e02be62b5b1defb150e383161913120441d", # gitleaks:allow -- public source SHA-256
      "app/models/reaction.rb" => "326ce309ae636dbd72f2c200ae46fe97722e8012cc0839579dce2c7dd23c909b", # gitleaks:allow -- public source SHA-256
      "app/models/role.rb" => "2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb", # gitleaks:allow -- public source SHA-256
      "app/models/setting.rb" => "e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2", # gitleaks:allow -- public source SHA-256
      "app/models/user.rb" => "5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1", # gitleaks:allow -- public source SHA-256
      "app/models/user_preference.rb" => "6f484115c4e17783987dab4e0742bd3b6fc10ea85dabc667cf5b55801b78b831", # gitleaks:allow -- public source SHA-256
      "app/views/news/show.api.rsb" => "064028958d2acfc49b13dabc1e4fe6976377befbb7089bc8d02e6ffc21609b7f", # gitleaks:allow -- public source SHA-256
      "config/application.rb" => "6cdc7384c24f20230c56fd9333fb0b632dffda279939a788c8fb24cc0e403288", # gitleaks:allow -- public source SHA-256
      "config/initializers/30-redmine.rb" => "582e77116b221708857c7af34db93fe097c46ba6d1cafa7030d2b64ef190d40d", # gitleaks:allow -- public source SHA-256
      "config/routes.rb" => "345f9869e4307b5766cd63e8c71b2b2c7f2c317ba04e9c81e557432478a85709", # gitleaks:allow -- public source SHA-256
      "config/settings.yml" => "3dcd873378ca5eef3aa83129465c5e3683d05d57b0c26ecfcc442dd814e970f3", # gitleaks:allow -- public source SHA-256
      "lib/redmine/access_control.rb" => "e78f72d6ae388a056d2820ee6e87519748099894d319f6248193a061f6a3a531", # gitleaks:allow -- public source SHA-256
      "lib/redmine/git_host/body_gate.rb" => "fe3a549c66ab64574175869a62404bf57c9c5671f8f84e11968072a1fac8b243", # gitleaks:allow -- public source SHA-256
      "lib/redmine/git_host/trusted_ingress.rb" => "03238aa7f64a6d29ca22f3f8a821f2e39198e23e64b2dd5be952ca7cfb3a9e64", # gitleaks:allow -- public source SHA-256
      "lib/redmine/hook.rb" => "51935ab597aaa7570cbbf2c145d38f493288ec6f99b59e714271992710ecc1cd", # gitleaks:allow -- public source SHA-256
      "lib/redmine/hook/listener.rb" => "6c6ee373daa0ccdc285b285c7abca916e46eb37d2443c252f55e3c88f7cd68be", # gitleaks:allow -- public source SHA-256
      "lib/redmine/hook/view_listener.rb" => "ab6edc6ebe80e3b377bb5c7688fa494d7bdc70bbd931a7bd01d9404c16409a1a", # gitleaks:allow -- public source SHA-256
      "lib/redmine/plugin_compatibility/mega_calendar_issue_guard.rb" => "a0a6d4e8cd26fe4df2844045dc7c70227967153f0e7a0cdae74b30803815f0e5", # gitleaks:allow -- public source SHA-256
      "lib/redmine/plugin.rb" => "72445250fc4dd92761d783d815047755192a5c99f2602628caaed666d204fee4", # gitleaks:allow -- public source SHA-256
      "lib/redmine/plugin_loader.rb" => "2985dd12a247836c7f33fe486441cf6716f0cf07c0d8f2c7d993ef2d25699ac2", # gitleaks:allow -- public source SHA-256
      "lib/redmine/preparation.rb" => "3f47ea2cd281012d8351c88537bebb76650e9f7db400b8cd56526edae10a389c", # gitleaks:allow -- public source SHA-256
      "lib/redmine/project_detail_xml_owner_guard.rb" => "b91a995703190d5b2a0f2542039811e0685258451677899abbcdc7cc4ee0ceef", # gitleaks:allow -- public source SHA-256
      "lib/redmine/project_jump_box.rb" => "e5dc6e7dfe44954d4e6d949bb3055c470bc47a5dc141093bd81cf1445c7ad0f9", # gitleaks:allow -- public source SHA-256
      "lib/redmine/projects_xml_owner_guard.rb" => "41cf284671837182efb1b5dfec01df0bdf406d283cb8cce07a397a692c18a83f", # gitleaks:allow -- public source SHA-256
      "lib/redmine/reaction.rb" => "4ceead4c855c4c05d26c72d90615feeb64b616d3cb401f32eaba0f0e01ef1b31", # gitleaks:allow -- public source SHA-256
      "lib/redmine/sudo_mode.rb" => "67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21", # gitleaks:allow -- public source SHA-256
      "lib/redmine/views/api_template_handler.rb" => "845549c27cf86acc68f0b8bdde7282e7a68a1e11fcb6baa77e21b506c213fbbc", # gitleaks:allow -- public source SHA-256
      "lib/redmine/views/builders.rb" => "7df3dd257f0c5ecdb2af6edcd14e9dff56945bb4e84bc8a1edb266786d53fe97", # gitleaks:allow -- public source SHA-256
      "lib/redmine/views/builders/structure.rb" => "33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b", # gitleaks:allow -- public source SHA-256
      "lib/redmine/views/builders/xml.rb" => "a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273", # gitleaks:allow -- public source SHA-256
      "requirements-python-front-controller.txt" => "fe2a5f9ba6f9faa2479f79407d46077f59c4957f6a1e49158553ac54bd604b70", # gitleaks:allow -- public source SHA-256
      "tools/python_front_controller.py" => "5861b8031c3cc533cd7f6560e662fd1903aeefd183ee5a94d735a53ad6093ba2", # gitleaks:allow -- public source SHA-256
      "tools/python_puma_transport.py" => "e3bfd37f7a7ad1b7226836030201ba6c67ec36cee905225af8676386c8d549a4", # gitleaks:allow -- public source SHA-256
      "tools/python_news_index_route.py" => "06ba9ebe6d3560b501d3ff7fdd7d1b0361959253a25209b0577824c18c25b8e7", # gitleaks:allow -- public source SHA-256
      "tools/python_news_route.py" => "7b0a2b06219d77b85f10a879c54e1404387f7b2bd851cd8a939b6655890daf8f", # gitleaks:allow -- public source SHA-256
      "tools/python_project_detail_xml_route.py" => "fda9c6f7ed23e4400aa70084d224bd100a64f31eb35b3697886d6eafb0160628", # gitleaks:allow -- public source SHA-256
      "tools/python_project_route.py" => "fc8515f9944e54546bd9f802c6150a3042f189b55df591d095f2ad9ce7a4c5c3", # gitleaks:allow -- public source SHA-256
      "tools/python_projects_xml_route.py" => "af034c674d1af6dc75787579dfa6fb40cdb1ce20a2896a0839655c7004715ee6", # gitleaks:allow -- public source SHA-256
      "tools/python_news_detail_xml_route.py" => "668a8c8043b50b3d4f577cb52912227fe9d7a027a70476d8d3f5563f34d355f5", # gitleaks:allow -- public source SHA-256
    }.freeze
    GEM_SOURCE_SHA256 = {
      ["actionpack", "8.1.4.1", "lib/abstract_controller/base.rb"] => "375bc049e582928b77900860c82438306573855292a9a5a59f9801fca131680f", # gitleaks:allow -- public source SHA-256
      ["actionpack", "8.1.4.1", "lib/abstract_controller/callbacks.rb"] => "618d391e797c8eda595353c72d192078399c50155f3117953d0583833ccc41ad", # gitleaks:allow -- public source SHA-256
      ["actionpack", "8.1.4.1", "lib/action_controller/metal/instrumentation.rb"] => "f0c6140101ae81fbd90663c4a639183a816e89be618611816990a6378adaf99a", # gitleaks:allow -- public source SHA-256
      ["actionpack", "8.1.4.1", "lib/action_controller/metal/params_wrapper.rb"] => "d8047fc03be91b3f65045c9fee5685fec59a2d9bee14739790989d133eb6c1a2", # gitleaks:allow -- public source SHA-256
      ["actionpack", "8.1.4.1", "lib/action_controller/metal/rendering.rb"] => "0990485945157fc899b5b96baeefdccb4f43413f20cf204a7f306bc70979f2de", # gitleaks:allow -- public source SHA-256
      ["actionpack", "8.1.4.1", "lib/action_controller/metal/rescue.rb"] => "2074eeb3e9dd13a667ee631c6287aed86e3a323f49a7f947a3e7b9b3d4acf42c", # gitleaks:allow -- public source SHA-256
      ["activemodel", "8.1.4.1", "lib/active_model/attribute_methods.rb"] => "727915ea8a05e84ebbefd5be1864eb3accc26f8a64698ca197d4c7833120ace0", # gitleaks:allow -- public source SHA-256
      ["activerecord", "8.1.4.1", "lib/active_record/associations/association.rb"] => "6ec210a4732532a7d1e09341bf9bfae58f9c0101d94df83dbb92c1edf9f65918", # gitleaks:allow -- public source SHA-256
      ["activerecord", "8.1.4.1", "lib/active_record/associations/belongs_to_association.rb"] => "a217b081062ba9b698714d29d2ee7d21739d133a6eb3d2fecfd4f92da75b70d5", # gitleaks:allow -- public source SHA-256
      ["activerecord", "8.1.4.1", "lib/active_record/associations/builder/association.rb"] => "dc6ac6d3439dca86efcb3aaf11ed5bf6c05a2df6cbe5c29ec9cd81b83e6a7b84", # gitleaks:allow -- public source SHA-256
      ["activerecord", "8.1.4.1", "lib/active_record/associations/builder/belongs_to.rb"] => "9b6b6ef8171466aeff443333a7d2d5369502ee7ef4cd68fd9c8c83e773c9819e", # gitleaks:allow -- public source SHA-256
      ["activerecord", "8.1.4.1", "lib/active_record/associations/singular_association.rb"] => "412000fdcc69c30c776196fd3732fa67aad07779675adce98692e37bf03344b8", # gitleaks:allow -- public source SHA-256
      ["activerecord", "8.1.4.1", "lib/active_record/attribute_methods/primary_key.rb"] => "d3d1327011e67006226e781a8be4fb3d0546424e904945aedfb5e0c8078e7f67", # gitleaks:allow -- public source SHA-256
      ["activerecord", "8.1.4.1", "lib/active_record/attribute_methods/query.rb"] => "b1a787c00a290cf66478768ead81032afde78194467014aba673f05b7cc5bbee", # gitleaks:allow -- public source SHA-256
      ["activerecord", "8.1.4.1", "lib/active_record/querying.rb"] => "1b04b14115fd59910be8bd3ac817535eb232dcb75c64b649591c49f089d1a604", # gitleaks:allow -- public source SHA-256
      ["activerecord", "8.1.4.1", "lib/active_record/railties/controller_runtime.rb"] => "6c903573152714144583fe5a28fdfec1e6fe7daca0f48bb61a82baaf5f4f0724", # gitleaks:allow -- public source SHA-256
      ["activerecord", "8.1.4.1", "lib/active_record/relation.rb"] => "27d13a660dc156078b3307294151dcd7b1065518ac2a06fb7e424cc31983e750", # gitleaks:allow -- public source SHA-256
      ["activerecord", "8.1.4.1", "lib/active_record/relation/finder_methods.rb"] => "e9abb4763947367662c0bd9ddeb0b496f4a1f738ac8d50370f95af33109526f0", # gitleaks:allow -- public source SHA-256
      ["activerecord", "8.1.4.1", "lib/active_record/scoping/named.rb"] => "51e212ad2df59ce030e1e7611d01d349e13fe2c367b0b2c9dea518009a9471b2", # gitleaks:allow -- public source SHA-256
      ["activesupport", "8.1.4.1", "lib/active_support/callbacks.rb"] => "38f01e0ad0d5a841bef268b75ff0c943219be73e07eb3db51edd3e8a57b064e5", # gitleaks:allow -- public source SHA-256
      ["activesupport", "8.1.4.1", "lib/active_support/core_ext/object/blank.rb"] => "203eefc5b094f4a0f5bf68b4c34198891127f52ed7825e146c2fa089a46f8ec7", # gitleaks:allow -- public source SHA-256
      ["activesupport", "8.1.4.1", "lib/active_support/core_ext/string/inflections.rb"] => "a268ec6e21c007b775f1cc9c9a28d219e3ea3987e84963c791038b9bbe3dd283", # gitleaks:allow -- public source SHA-256
      ["activesupport", "8.1.4.1", "lib/active_support/inflector/methods.rb"] => "5d18bda3d601d773b1e281f4fd8f3b9f158b2eb52783efc7024b2afb82b2f3c6", # gitleaks:allow -- public source SHA-256
      ["activesupport", "8.1.4.1", "lib/active_support/security_utils.rb"] => "3ca31ed98bd08e93305d75ad0e09d9427e40a85f2c20df70505cb3e9256e571f", # gitleaks:allow -- public source SHA-256
      ["builder", "3.3.0", "lib/builder/xchar.rb"] => "7b0b25c8e5ea4177984afb14e9b821687760b74078b0165f7ed30c65bd02d9fc", # gitleaks:allow -- public source SHA-256
      ["builder", "3.3.0", "lib/builder/xmlbase.rb"] => "2cea1cc311a12a4e4e0d06e384d47703ee3dd5f5c18685ff9e6ffafd4f680567", # gitleaks:allow -- public source SHA-256
      ["builder", "3.3.0", "lib/builder/xmlmarkup.rb"] => "a35514046456661d618a9595ae36f13ee451ac68b07ba862b5ef1b96410a3aee", # gitleaks:allow -- public source SHA-256
      ["rack", "3.2.9", "lib/rack/conditional_get.rb"] => "c6f275795b780a8f18c753b91722f4ed2876a359598b0d14ddc640dd4a1bf1a4", # gitleaks:allow -- public source SHA-256
      ["rack", "3.2.9", "lib/rack/content_length.rb"] => "3c60e3d13da315acf2a2c575d4823c29278255fac9df97c738d7a8a741fff042", # gitleaks:allow -- public source SHA-256
      ["rack", "3.2.9", "lib/rack/etag.rb"] => "10c8723fc6ba62aa36de744528b327603ef8f329ed5acf87cd96b5a62bb00937", # gitleaks:allow -- public source SHA-256
      ["rack", "3.2.9", "lib/rack/head.rb"] => "de722968f132af7729e6ad5781cca21a54783d7b688cc874cce7549c6afc609f", # gitleaks:allow -- public source SHA-256
    }.freeze
    EXPECTED_CALLBACKS = [
      ["before", "guard_python_news_detail_xml_builtins", [["AbstractController::Callbacks::ActionFilter", ["guard_python_news_detail_xml_builtins"], "only", ["show"]]], []],
      ["around", "track_python_news_detail_xml_sql", [["AbstractController::Callbacks::ActionFilter", ["track_python_news_detail_xml_sql"], "only", ["show"]]], []],
      ["around", "track_python_project_news_index_xml_sql", [["AbstractController::Callbacks::ActionFilter", ["track_python_project_news_index_xml_sql"], "only", ["index"]]], []],
      ["around", "track_python_global_news_index_sql", [["AbstractController::Callbacks::ActionFilter", ["track_python_global_news_index_sql"], "only", ["index"]]], []],
      ["around", "track_python_news_global_index_xml_sql", [["AbstractController::Callbacks::ActionFilter", ["track_python_news_global_index_xml_sql"], "only", ["index"]]], []],
      ["before", "guard_wiki_extensions_emoticon", [], []],
      ["around", "track_python_users_detail_sql", [], []],
      ["before", "guard_python_users_detail_builtins", [], []],
      ["around", "track_python_empty_search_sql", [], []],
      ["around", "track_python_queries_index_sql", [], []],
      ["before", "guard_python_queries_index_builtins", [], []],
      ["before", "verify_authenticity_token", [], []],
      ["after", "verify_same_origin_request", [], []],
      ["before", "api_session", [], []],
      ["before", "session_expiration", [], []],
      ["before", "user_setup", [], []],
      ["before", "check_if_login_required", [], []],
      ["before", "set_localization", [], []],
      ["before", "check_password_change", [], []],
      ["before", "check_twofa_activation", [], []],
      ["after", "record_project_usage", [], []],
      ["around", "sudo_mode", [], []],
      ["before", "find_model_object", [], [["AbstractController::Callbacks::ActionFilter", ["find_model_object"], "except", ["create", "index", "new"]]]],
      ["before", "find_project_from_association", [], [["AbstractController::Callbacks::ActionFilter", ["find_project_from_association"], "except", ["create", "index", "new"]]]],
      ["before", "find_project_by_project_id", [["AbstractController::Callbacks::ActionFilter", ["find_project_by_project_id"], "only", ["create"]]], []],
      ["before", "authorize", [], [["AbstractController::Callbacks::ActionFilter", ["authorize"], "except", ["index", "new"]]]],
      ["before", "find_optional_project", [["AbstractController::Callbacks::ActionFilter", ["find_optional_project"], "only", ["index", "new"]]], []],
    ].freeze
    METHOD_PINS = [
      ["NewsController", "show", "instance", "NewsController", "repo:app/controllers/news_controller.rb"],
      ["NewsController", "python_news_detail_preflight?", "instance", "NewsController", "repo:app/controllers/news_controller.rb"],
      ["NewsController", "api_request?", "instance", "ApplicationController", "repo:app/controllers/application_controller.rb"],
      ["ApplicationController", "find_model_object", "instance", "ApplicationController", "repo:app/controllers/application_controller.rb"],
      ["ApplicationController", "find_project_from_association", "instance", "ApplicationController", "repo:app/controllers/application_controller.rb"],
      ["ApplicationController", "authorize", "instance", "ApplicationController", "repo:app/controllers/application_controller.rb"],
      ["ApplicationController", "record_project_usage", "instance", "ApplicationController", "repo:app/controllers/application_controller.rb"],
      ["ApplicationController", "api_session", "instance", "ApplicationController", "repo:app/controllers/application_controller.rb"],
      ["ApplicationController", "user_setup", "instance", "ApplicationController", "repo:app/controllers/application_controller.rb"],
      ["ApplicationController", "check_if_login_required", "instance", "ApplicationController", "repo:app/controllers/application_controller.rb"],
      ["News", "project", "instance", "News::GeneratedAssociationMethods", "gem:activerecord-8.1.4.1/lib/active_record/associations/builder/association.rb"],
      ["News", "author", "instance", "News::GeneratedAssociationMethods", "gem:activerecord-8.1.4.1/lib/active_record/associations/builder/association.rb"],
      ["News", "title", "instance", "News::GeneratedAttributeMethods", "gem:activemodel-8.1.4.1/lib/active_model/attribute_methods.rb"],
      ["News", "summary", "instance", "News::GeneratedAttributeMethods", "gem:activemodel-8.1.4.1/lib/active_model/attribute_methods.rb"],
      ["News", "description", "instance", "News::GeneratedAttributeMethods", "gem:activemodel-8.1.4.1/lib/active_model/attribute_methods.rb"],
      ["News", "created_on", "instance", "News::GeneratedAttributeMethods", "gem:activemodel-8.1.4.1/lib/active_model/attribute_methods.rb"],
      ["News", "project_id", "instance", "News::GeneratedAttributeMethods", "gem:activemodel-8.1.4.1/lib/active_model/attribute_methods.rb"],
      ["News", "author_id", "instance", "News::GeneratedAttributeMethods", "gem:activemodel-8.1.4.1/lib/active_model/attribute_methods.rb"],
      ["News", "id", "instance", "ActiveRecord::AttributeMethods::PrimaryKey", "gem:activerecord-8.1.4.1/lib/active_record/attribute_methods/primary_key.rb"],
      ["News", "visible?", "instance", "News", "repo:app/models/news.rb"],
      ["News", "reaction_detail", "instance", "Redmine::Reaction::Reactable", "repo:lib/redmine/reaction.rb"],
      ["News", "comments", "instance", "News::GeneratedAssociationMethods", "gem:activerecord-8.1.4.1/lib/active_record/associations/builder/association.rb"],
      ["News", "attachments", "instance", "News::GeneratedAssociationMethods", "gem:activerecord-8.1.4.1/lib/active_record/associations/builder/association.rb"],
      ["Comment", "reaction_detail", "instance", "Redmine::Reaction::Reactable", "repo:lib/redmine/reaction.rb"],
      ["Comment", "reactions", "instance", "Comment::GeneratedAssociationMethods", "gem:activerecord-8.1.4.1/lib/active_record/associations/builder/association.rb"],
      ["Reaction", "user", "instance", "Reaction::GeneratedAssociationMethods", "gem:activerecord-8.1.4.1/lib/active_record/associations/builder/association.rb"],
      ["Reaction", "reactable", "instance", "Reaction::GeneratedAssociationMethods", "gem:activerecord-8.1.4.1/lib/active_record/associations/builder/association.rb"],
      ["Reaction", "reactable_id", "instance", "Reaction::GeneratedAttributeMethods", "gem:activemodel-8.1.4.1/lib/active_model/attribute_methods.rb"],
      ["Reaction::Detail", "initialize", "instance", "Reaction::Detail", "repo:app/models/reaction.rb"],
      ["Reaction::Detail", "reaction_count", "instance", "Reaction::Detail", "repo:app/models/reaction.rb"],
      ["Project", "active?", "instance", "Project", "repo:app/models/project.rb"],
      ["Project", "is_public?", "instance", "Project::GeneratedAttributeMethods", "gem:activemodel-8.1.4.1/lib/active_model/attribute_methods.rb"],
      ["Project", "visible?", "instance", "Project", "repo:app/models/project.rb"],
      ["Project", "parent", "instance", "Project::GeneratedAssociationMethods", "gem:activerecord-8.1.4.1/lib/active_record/associations/builder/association.rb"],
      ["Project", "id", "instance", "ActiveRecord::AttributeMethods::PrimaryKey", "gem:activerecord-8.1.4.1/lib/active_record/attribute_methods/primary_key.rb"],
      ["Project", "name", "instance", "Project::GeneratedAttributeMethods", "gem:activemodel-8.1.4.1/lib/active_model/attribute_methods.rb"],
      ["Project", "enabled_module", "instance", "Project", "repo:app/models/project.rb"],
      ["AnonymousUser", "logged?", "instance", "AnonymousUser", "repo:app/models/anonymous_user.rb"],
      ["AnonymousUser", "builtin_role", "instance", "AnonymousUser", "repo:app/models/anonymous_user.rb"],
      ["User", "admin?", "instance", "User", "repo:app/models/user.rb"],
      ["User", "allowed_to?", "instance", "User", "repo:app/models/user.rb"],
      ["User", "name", "instance", "User", "repo:app/models/user.rb"],
      ["User", "roles_for_project", "instance", "User", "repo:app/models/user.rb"],
      ["User", "project_ids_by_role", "instance", "User", "repo:app/models/user.rb"],
      ["Role", "allowed_to?", "instance", "Role", "repo:app/models/role.rb"],
      ["Role", "anonymous?", "instance", "Role", "repo:app/models/role.rb"],
      ["Role", "permissions", "instance", "Role::GeneratedAttributeMethods", "gem:activemodel-8.1.4.1/lib/active_model/attribute_methods.rb"],
      ["Redmine::ProjectJumpBox", "project_used", "instance", "Redmine::ProjectJumpBox", "repo:lib/redmine/project_jump_box.rb"],
      ["Comment", "preload_reaction_details", "singleton", "Redmine::Reaction::Reactable::ClassMethods", "repo:lib/redmine/reaction.rb"],
      ["Reaction", "build_detail_map_for", "singleton", "#<Class:Reaction(id: integer, reactable_type: string, reactable_id: integer, user_id: integer, created_at: datetime, updated_at: datetime)>", "repo:app/models/reaction.rb"],
      ["Reaction", "visible", "singleton", "#<Class:Reaction(id: integer, reactable_type: string, reactable_id: integer, user_id: integer, created_at: datetime, updated_at: datetime)>", "gem:activerecord-8.1.4.1/lib/active_record/scoping/named.rb"],
      ["Reaction", "for_reactable", "singleton", "#<Class:Reaction(id: integer, reactable_type: string, reactable_id: integer, user_id: integer, created_at: datetime, updated_at: datetime)>", "gem:activerecord-8.1.4.1/lib/active_record/scoping/named.rb"],
      ["Redmine::Reaction", "visible?", "singleton", "#<Class:Redmine::Reaction>", "repo:lib/redmine/reaction.rb"],
      ["Setting", "reactions_enabled?", "singleton", "#<Class:Setting(id: integer, name: string, value: text, updated_on: datetime)>", "repo:app/models/setting.rb"],
      ["Setting", "rest_api_enabled?", "singleton", "#<Class:Setting(id: integer, name: string, value: text, updated_on: datetime)>", "repo:app/models/setting.rb"],
      ["Setting", "login_required?", "singleton", "#<Class:Setting(id: integer, name: string, value: text, updated_on: datetime)>", "repo:app/models/setting.rb"],
      ["Setting", "user_format", "singleton", "#<Class:Setting(id: integer, name: string, value: text, updated_on: datetime)>", "repo:app/models/setting.rb"],
      ["Project", "allowed_to_condition", "singleton", "#<Class:Project(id: integer, name: string, description: text, homepage: string, is_public: boolean, parent_id: integer, created_on: datetime, updated_on: datetime, identifier: string, status: integer, lft: integer, rgt: integer, inherit_members: boolean, default_version_id: integer, default_assigned_to_id: integer, default_issue_query_id: integer)>", "repo:app/models/project.rb"],
      ["User", "visible", "singleton", "#<Class:Principal(id: integer, login: string, hashed_password: string, firstname: string, lastname: string, admin: boolean, status: integer, last_login_on: datetime, language: string, auth_source_id: integer, created_on: datetime, updated_on: datetime, type: string, mail_notification: string, salt: string, must_change_passwd: boolean, passwd_changed_on: datetime, twofa_scheme: string, twofa_totp_key: string, twofa_totp_last_used_at: integer, twofa_required: boolean)>", "gem:activerecord-8.1.4.1/lib/active_record/scoping/named.rb"],
      ["News", "acts_as_attachable", "singleton", "Redmine::Acts::Attachable::ClassMethods", "repo:lib/plugins/acts_as_attachable/lib/acts_as_attachable.rb"],
      ["Redmine::Hook", "listeners", "singleton", "#<Class:Redmine::Hook>", "repo:lib/redmine/hook.rb"],
      ["Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook", "view_layouts_base_html_head", "instance", "Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook", "repo:lib/redmine/plugin_compatibility/mega_calendar_issue_guard.rb"],
      ["Redmine::Views::ApiTemplateHandler", "call", "singleton", "#<Class:Redmine::Views::ApiTemplateHandler>", "repo:lib/redmine/views/api_template_handler.rb"],
      ["Redmine::Views::Builders::Xml", "output", "instance", "Redmine::Views::Builders::Xml", "repo:lib/redmine/views/builders/xml.rb"],
      ["Redmine::Views::Builders::Structure", "encode_value", "instance", "Redmine::Views::Builders::Structure", "repo:lib/redmine/views/builders/structure.rb"],
      ["NewsController", "run_callbacks", "instance", "ActiveSupport::Callbacks", "gem:activesupport-8.1.4.1/lib/active_support/callbacks.rb"],
      ["NewsController", "set_callback", "singleton", "ActiveSupport::Callbacks::ClassMethods", "gem:activesupport-8.1.4.1/lib/active_support/callbacks.rb"],
      ["Builder::XmlBase", "_escape_attribute", "instance", "Builder::XmlBase", "gem:builder-3.3.0/lib/builder/xmlbase.rb"],
      ["Builder::XmlBase", "_escape", "instance", "Builder::XmlBase", "gem:builder-3.3.0/lib/builder/xmlbase.rb"],
      ["Builder::XmlBase", "tag!", "instance", "Builder::XmlBase", "gem:builder-3.3.0/lib/builder/xmlbase.rb"],
      ["Builder::XChar", "encode", "singleton", "#<Class:Builder::XChar>", "gem:builder-3.3.0/lib/builder/xchar.rb"],
      ["Redmine::Views::Builders::Xml", "tag!", "instance", "Redmine::Views::Builders::Xml", "repo:lib/redmine/views/builders/xml.rb"],
      ["String", "blank?", "instance", "String", "gem:activesupport-8.1.4.1/lib/active_support/core_ext/object/blank.rb"],
    ].freeze
    EXPECTED_MIDDLEWARE = ["Redmine::GitHost::BodyGate", "Redmine::GitHost::TrustedIngress", "Rack::ContentLength", "Rack::Sendfile", "ActionDispatch::Static", "Propshaft::Server", "ActionDispatch::Executor", "ActiveSupport::Cache::Strategy::LocalCache::Middleware", "Rack::Runtime", "Rack::MethodOverride", "ActionDispatch::RequestId", "ActionDispatch::RemoteIp", "Rails::Rack::Logger", "ActionDispatch::ShowExceptions", "ActionDispatch::DebugExceptions", "ActionDispatch::ActionableExceptions", "ActionDispatch::Callbacks", "ActionDispatch::Cookies", "ActionDispatch::Session::CookieStore", "ActionDispatch::Flash", "ActionDispatch::ContentSecurityPolicy::Middleware", "Rack::Head", "Rack::ConditionalGet", "Rack::ETag", "Rack::TempfileReaper"].freeze
    # rubocop:enable Layout/LineLength

    def self.current?(controller)
      return false unless controller.instance_of?(NewsController) && controller.action_name == 'show'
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
      return false unless callbacks == EXPECTED_CALLBACKS && !Redmine::SudoMode.was_used?

      expected_hooks = [Redmine::Hook::ViewListener,
                        Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
      listeners = Redmine::Hook.listeners
      return false unless listeners.instance_of?(Array) &&
                          [[], expected_hooks].include?(listeners.map(&:class))

      attachment = News.reflect_on_association(:attachments)
      return false unless attachment&.macro == :has_many &&
                          attachment.options == {:as => :container, :dependent => :destroy,
                                                 :inverse_of => :container}

      actual_middleware = Rails.application.middleware.map do |item|
        item.klass.is_a?(Class) ? item.klass.name : item.klass.class.name
      end
      return false unless actual_middleware == EXPECTED_MIDDLEWARE

      [News, Project, Comment, ::Reaction, User, AnonymousUser, Role, Principal,
       Setting].each(&:define_attribute_methods)
      return false unless METHOD_PINS.all? do |type, name, kind, owner, source|
        klass = Object.const_get(type)
        actual = kind == 'singleton' ? klass.method(name) : klass.instance_method(name)
        location = if source.start_with?('repo:')
                     Rails.root.join(source.delete_prefix('repo:')).to_s
                   else
                     gem_name, relative = source.delete_prefix('gem:').split('/', 2)
                     File.join(Gem.loaded_specs.fetch(gem_name.split('-', 2).first).full_gem_path, relative)
                   end
        actual.owner.to_s == owner && actual.source_location&.first == location
      end

      [:news_detail_xml_marked?, :track_python_news_detail_xml_sql,
       :guard_python_news_detail_xml_builtins, :python_news_detail_xml_preflight?].each do |name|
        actual = NewsController.instance_method(name)
        return false unless actual.owner == NewsController &&
                            actual.source_location&.first == Rails.root.join('app/controllers/news_controller.rb').to_s
      end
      [:before, :after, :match?].each do |name|
        method = AbstractController::Callbacks::ActionFilter.instance_method(name)
        return false unless method.owner == AbstractController::Callbacks::ActionFilter &&
                            method.source_location&.first ==
                              File.join(Gem.loaded_specs.fetch('actionpack').full_gem_path,
                                        'lib/abstract_controller/callbacks.rb')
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
      method = NewsController.instance_method(:process_action)
      return false unless expected_chain.all? do |owner, gem_name, path|
        valid = method && method.owner == owner &&
                method.source_location&.first ==
                  File.join(Gem.loaded_specs.fetch(gem_name).full_gem_path, path)
        method = method&.super_method
        valid
      end && method.nil?

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.news do
        sample.id(2)
        sample.project(:id => 1, :name => "A & <B> \" Q\nR\rS")
        sample.author(:id => 2, :name => 'John "Smith"')
        sample.title('Hello & <world>')
        sample.description(nil)
        sample.created_on(Time.utc(2024, 1, 2, 3, 4, 5))
      end
      sample.output ==
        '<?xml version="1.0" encoding="UTF-8"?><news><id>2</id>' \
        '<project id="1" name="A &amp; &lt;B&gt; &quot; Q&#10;R&#13;S"/>' \
        '<author id="2" name="John &quot;Smith&quot;"/>' \
        '<title>Hello &amp; &lt;world&gt;</title><description/>' \
        '<created_on>2024-01-02T03:04:05Z</created_on></news>'
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError
      false
    end
  end
end
