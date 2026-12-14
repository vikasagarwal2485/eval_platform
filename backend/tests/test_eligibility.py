from app.core.eligibility import plan_turn_evaluators, same_family, same_model


def test_same_model_identical_local_names():
    assert same_model("qwen3:8b", "qwen3:8b")


def test_same_model_differing_tags_same_digest():
    digests = {"qwen3:8b": "sha256:abc", "qwen3:latest": "sha256:abc"}
    assert same_model("qwen3:8b", "qwen3:latest", digest_of=digests.get)


def test_same_model_differing_tags_different_digest():
    digests = {"qwen3:8b": "sha256:abc", "qwen3:32b": "sha256:def"}
    assert not same_model("qwen3:8b", "qwen3:32b", digest_of=digests.get)


def test_same_model_two_cloud_refs_same_provider_and_model():
    assert same_model("@openai-main/gpt-4o", "@openai-main/gpt-4o")


def test_same_model_two_cloud_refs_different_provider():
    assert not same_model("@openai-main/gpt-4o", "@openai-backup/gpt-4o")


def test_same_model_cloud_never_matches_by_digest():
    assert not same_model("@openai-main/gpt-4o", "@openai-main/gpt-4o-mini", digest_of=lambda _: "same")


def test_same_family_flags_different_sizes():
    assert same_family("qwen3:8b", "qwen3:32b")
    assert not same_family("qwen3:8b", "qwen3:8b")  # identical, not "same family different model"
    assert not same_family("qwen3:8b", "gemma3:4b")


def test_plan_two_eligible_evaluators():
    plan = plan_turn_evaluators(["B", "C"], ["A"])
    assert plan.eligible == ["B", "C"]
    assert plan.skip_reason is None


def test_plan_excludes_author_only_for_that_turn():
    plan = plan_turn_evaluators(["A", "B"], ["A"])
    assert plan.eligible == ["B"]


def test_plan_no_eligible_evaluator():
    plan = plan_turn_evaluators(["A"], ["A"])
    assert plan.eligible == []
    assert plan.skip_reason == "no_eligible_evaluator"


def test_plan_models_unknown():
    plan = plan_turn_evaluators(["A", "B"], [], models_unknown=True)
    assert plan.eligible == []
    assert plan.skip_reason == "agent_model_unknown"


def test_plan_empty_turn_models_is_unknown_even_without_the_flag():
    plan = plan_turn_evaluators(["A", "B"], [])
    assert plan.skip_reason == "agent_model_unknown"


def test_plan_flags_same_family():
    plan = plan_turn_evaluators(["qwen3:32b"], ["qwen3:8b"])
    assert plan.eligible == ["qwen3:32b"]
    assert plan.same_family == ["qwen3:32b"]


# add-config-first-agent-harness: gateway-reported concrete models of local deployments
def test_same_model_ignores_a_litellm_local_provider_prefix():
    assert same_model("ollama_chat/qwen3:8b", "qwen3:8b")
    assert same_model("qwen3:8b", "ollama/qwen3:8b")
    assert not same_model("ollama_chat/qwen3:8b", "qwen3:32b")
    assert not same_model("ollama_chat/gpt-4o", "@openai-main/gpt-4o")


def test_same_family_ignores_a_litellm_local_provider_prefix():
    assert same_family("ollama_chat/qwen3:8b", "qwen3:32b")


def test_a_gateway_routed_turn_excludes_its_own_local_model_as_evaluator():
    plan = plan_turn_evaluators(["qwen3:8b", "gemma4:e4b"], ["ollama_chat/qwen3:8b"])
    assert plan.eligible == ["gemma4:e4b"]


# add-ollama-provider-kind: `@ollama-main/<model>` is the Ollama model `<model>` behind a registered provider
def test_a_reference_to_an_ollama_kind_provider_is_its_ollama_model():
    local = {"ollama-main"}
    assert same_model("@ollama-main/gemma4:e4b", "gemma4:e4b", local_providers=local)
    assert same_model("@ollama-main/gemma4:e4b", "ollama_chat/gemma4:e4b", local_providers=local)
    assert not same_model("@ollama-main/gemma4:e4b", "qwen3:8b", local_providers=local)
    assert same_family("@ollama-main/qwen3:32b", "ollama_chat/qwen3:8b", local_providers=local)
    # only for a provider registered as `ollama`: an enterprise provider's model of the same name is a different model
    assert not same_model("@ollama-main/gemma4:e4b", "gemma4:e4b")
    assert not same_model("@openai-main/gpt-4o", "ollama_chat/gpt-4o", local_providers=local)


def test_an_ollama_provider_evaluator_never_judges_its_own_models_turn():
    plan = plan_turn_evaluators(["@ollama-main/gemma4:e4b", "@ollama-main/qwen3:8b"], ["ollama_chat/gemma4:e4b"],
                                local_providers={"ollama-main"})
    assert plan.eligible == ["@ollama-main/qwen3:8b"]
