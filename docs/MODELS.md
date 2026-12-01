# Use a model from Strandcase

The installed `strandcase model` command can ask named questions about evidence using the Jev System One protocol, or send a text prompt to an OpenAI-compatible Chat Completions API. It works on Linux, macOS and Windows without a running workspace. Each invocation sends the standard input you supply to the endpoint you select. It writes the result to standard output. It does not read or update your case database.

## Check a relationship in Foundry

On the Ubuntu workspace installation, choose a decision provider when opening Foundry. The desktop and browser modes use the same setting. Make the provider key available in your environment before starting the workspace.

```sh
strandcase desktop --decision-provider typesafe
# Or open the browser site using Venice:
strandcase workspace --site --decision-provider venice
```

For a compatible service, pass `--decision-provider compatible --decision-endpoint URL --decision-model MODEL`. If the service needs a bearer token, add `--decision-key-env NAME` using the name of the environment variable that holds it. Custom URLs are keyless by default. HTTPS and loopback HTTP are supported. Omit the decision provider to run the workspace with evidence checking disabled.

1. On an ontology with a current load, open **Review** and select a held relationship that has a source quotation.
2. Read the relationship, the quotation, the destination and the model. Select **Check evidence** to send that relationship and passage. Opening the card makes no inference request.
3. Read **Supported by the quotation**, **Contradicted by the quotation** or **Insufficient evidence**. **Open cited passage** returns to the specific document and span in that load.
4. Use Foundry’s existing approval or rejection controls to record your decision. Foundry records who made it. An approval may show as pending while Foundry reprocesses the document and applies it to the graph.

The service rereads the claim and citation from the current load and checks the selected text against the original section’s UTF-8 bytes. A changed load, statement, quote or provider configuration requires a fresh check. The model’s answer is advisory. A fresh workspace needs a loaded ontology with held claims before there is a relationship to review. [Agent and extraction coverage](PARITY.md) · [Local workspace setup](MCP.md)

## Ask a decision model

Save the following fictional case as `case.json`. The answer names match the keys under `questions`, so a caller can associate each result with the evidence it asked about.

```json
{
  "state": "The north gallery received three paintings on Tuesday.",
  "questions": {
    "arrived_tuesday": {
      "type": "choice",
      "instructions": "Classify the claim that the paintings arrived on Tuesday.",
      "criteria": {
        "supported": "The record supports the claim.",
        "contradicted": "The record contradicts the claim.",
        "insufficient": "The record does not settle the claim."
      }
    }
  }
}
```

Choose one command and make the corresponding provider key available in the environment. For PowerShell, pipe `Get-Content -Raw case.json` to the command in place of the shell input redirection.

```sh
strandcase model decide --provider typesafe < case.json
strandcase model decide --provider venice < case.json
strandcase model decide --endpoint http://127.0.0.1:9000/v1/systemone --model my-jev < case.json
```

TypeSafe uses `TYPESAFE_API_KEY` and defaults to `jev-1.14.0`. Venice uses `VENICE_API_KEY` and defaults to `jev-latest`. Select another model with `--model`. For a compatible service, `--endpoint` accepts the full decision URL, including a custom path. Supply a model on the command line or in the JSON. The response preserves typed answers, confidence, probabilities and usage when supplied. Both hosted services document `noul`, `choice` and `score`. TypeSafe also documents image `box` questions. [TypeSafe System One](https://docs.typesafe.ai/api/system-one) · [Venice decisions](https://docs.venice.ai/guides/features/decisions)

## Chat and discover model limits

```sh
printf '%s\n' 'Summarize this record: The gallery received three paintings.' |
  strandcase model chat --provider venice --model google-gemma-4-26b-a4b-it
strandcase model info --provider venice --model google-gemma-4-26b-a4b-it
```

For another compatible provider, supply the API base including its path prefix. The command appends `/chat/completions` or uses the model metadata routes beneath that base. A custom URL is keyless by default. To authenticate, specify the name of the environment variable holding its bearer token. Hosted presets use their corresponding provider key. Remote connections use HTTPS. Plain HTTP is available on loopback.

```sh
printf '%s\n' 'Summarize the gallery record in one sentence.' |
  strandcase model chat --base-url http://127.0.0.1:8080/v1 --model chat-latest
strandcase model info --base-url https://models.example.org/v1 \
  --api-key-env CASE_MODEL_KEY --model my-model
```

Ordinary chat sends only `model` and `messages`. This works with endpoints that reject explicit token settings. `model info` reads the provider’s model metadata and reports the total context window and maximum output separately. A `null` value means the service did not advertise that limit. It tells you nothing about remaining space after a particular prompt. For example, Venice advertised a 256,000-token context window and a 16,384-token output ceiling for `google-gemma-4-26b-a4b-it`. [Venice model metadata](https://docs.venice.ai/api-reference/endpoint/models/list) · [OpenAI model metadata](https://developers.openai.com/api/reference/resources/models/methods/retrieve/)

Set `--max-output-tokens N` when a request needs a hard output cap. If an endpoint rejects one supported parameter name, Strandcase can submit the same cap using the other name. If the endpoint rejects both, the command reports an error. Foundry Assistant separately reserves an 8,192-token output budget for a tool turn and keeps that ceiling when negotiating a parameter name. A provider that accepts only cap-free requests can still be used through ordinary `model chat`. [Foundry Assistant’s tool capability check](../upstream/foundry/backend/agent/llm/check.go)

In a live Linux CLI check, direct Jev and Jev through Venice each classified all six fictional evidence claims correctly, including both claims with insufficient evidence. The batches took 341 ms and 444 ms respectively, including process startup. Venice also answered a separate synthetic text prompt through Chat Completions with token settings omitted. The cross-platform package test exercises this request shape with a loopback `chat-latest` endpoint. [Evidence fixture](../scripts/evaluate_system1.py) · [Package test](../scripts/ci/smoke_model_endpoints.py)

These commands are available independently of Foundry’s title, draft, extraction and cited Ask services. See the local title setup and the remaining agent contracts for those workflows. [Local titles](AGENT.md) · [Feature parity](PARITY.md)
