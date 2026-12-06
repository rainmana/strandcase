// SPDX-License-Identifier: Apache-2.0
package titleagent

import (
	"context"
	"encoding/json"
	"maps"
	"math"
	"slices"
	"strings"

	"github.com/BurntSushi/toml"
	pb "github.com/helixdb/helix-foundry/backend/pb/gen/go/ontology_agent/v1"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

const portableRouteID = "extraction.documents"

type revisionDefinition struct {
	Ontology  string `json:"ontology_toml"`
	Mappings  string `json:"mappings_toml"`
	View      string `json:"draft_json"`
	Questions string `json:"questions_json"`
}

type revisionItem struct {
	ID   string  `json:"item_id"`
	TOML *string `json:"toml,omitempty"`
}

type revisionRequest struct {
	Definition revisionDefinition `json:"definition"`
	Edits      []struct {
		Put    *revisionItem `json:"put"`
		Remove *revisionItem `json:"remove"`
	} `json:"edits"`
	Eval   json.RawMessage `json:"eval"`
	Origin json.RawMessage `json:"origin"`
}

type revisionView struct {
	Draft struct {
		Rev          uint32                     `json:"rev"`
		Base         json.RawMessage            `json:"base_version"`
		Items        map[string]draftReviewItem `json:"items"`
		LeftOut      []json.RawMessage          `json:"left_out"`
		Questions    []json.RawMessage          `json:"questions,omitempty"` // Foundry moves these to the definition when saving a Turn.
		Acknowledged []json.RawMessage          `json:"acknowledged"`
		Lint         []json.RawMessage          `json:"lint"`
	} `json:"draft"`
	Ontology   string          `json:"ontology_toml"`
	Mappings   string          `json:"mappings_toml"`
	Provenance draftProvenance `json:"strandcase_document_draft"`
}

type routeSettings struct {
	Documents, Links []string
	Create           map[string]bool
}

// Decode only the complete [extractions.documents] table produced by renderDraft.
// Exact map keys keep TOML case-sensitive. Never persist user-supplied comments or unrelated fields.
func readDocumentRoute(raw string) (routeSettings, bool) {
	var r routeSettings
	var root map[string]map[string]map[string]toml.Primitive
	md, err := toml.Decode(raw, &root)
	fields := root["extractions"]["documents"]
	if err != nil || len(root) != 1 || len(root["extractions"]) != 1 || len(fields) != 3 {
		return r, false
	}
	var types map[string]map[string]bool
	for name, dest := range map[string]any{"documents": &r.Documents, "links": &r.Links, "types": &types} {
		field, ok := fields[name]
		if !ok || md.PrimitiveDecode(field, dest) != nil {
			return r, false
		}
	}
	if len(r.Documents) != 1 || r.Links == nil || len(types) == 0 || len(types) > 16 || len(r.Links) > 32 {
		return r, false
	}
	r.Create = make(map[string]bool, len(types))
	for name, options := range types {
		create, ok := options["create"]
		if !ok || len(options) != 1 || !draftTypeName.MatchString(name) {
			return r, false
		}
		r.Create[name] = create
	}
	return r, true
}

func (v *revisionView) cited(id, snippet string) bool {
	p, ok := v.Provenance.Passages[id]
	item := v.Draft.Items[id]
	return ok && item.Status == "proposed" && item.TOML == snippet && strings.Contains(v.Ontology, snippet) &&
		sourceID.MatchString(p.DocID) && boundedDraftText(p.Quote, 512, true) && digest.MatchString("sha256:"+p.SHA256) &&
		p.StartByte >= 0 && p.EndByte <= maxDocumentBytes && p.EndByte > p.StartByte && p.EndByte-p.StartByte == len(p.Quote)
}

// A revision reuses the evidence established by the original Turn. Check that
// its saved view, schema, route and citations still describe the same items.
func (v *revisionView) readParent(d revisionDefinition) (routeSettings, bool) {
	var questions []json.RawMessage
	if !strict([]byte(d.View), v) || !strict([]byte(d.Questions), &questions) || questions == nil || len(questions) != 0 ||
		v.Ontology != d.Ontology || v.Mappings != d.Mappings || v.Draft.Rev == 0 || v.Draft.Rev == math.MaxUint32 ||
		string(v.Draft.Base) != "null" || len(v.Draft.Lint) != 0 || len(v.Draft.LeftOut) != 0 || len(v.Draft.Questions) != 0 || len(v.Draft.Acknowledged) != 0 ||
		v.Provenance.Version != 1 || !boundedDraftText(v.Provenance.SetID, 256, false) {
		return routeSettings{}, false
	}
	item := v.Draft.Items[portableRouteID]
	route, ok := readDocumentRoute(item.TOML)
	validState := item.Status == "proposed" && v.Draft.Rev == 1 ||
		item.Status == "user_edited" && item.Basis != nil && *item.Basis == "process" && v.Draft.Rev > 1
	if !ok || !validState || d.Mappings != draftMappingsHeader+item.TOML || route.Documents[0] != v.Provenance.SetID {
		return routeSettings{}, false
	}
	var schema struct {
		Version string
		Types   map[string]struct{ Description string }
		Links   map[string]struct{ From, To, Description string }
	}
	md, err := toml.Decode(d.Ontology, &schema)
	if err != nil || len(md.Undecoded()) != 0 || schema.Version != "draft" || len(schema.Types) != len(route.Create) ||
		len(schema.Links) != len(route.Links) || len(v.Provenance.Passages) != len(schema.Types)+len(schema.Links) ||
		len(v.Draft.Items) != len(v.Provenance.Passages)+1 {
		return routeSettings{}, false
	}
	for name, t := range schema.Types {
		_, routed := route.Create[name]
		if !routed || !boundedDraftText(t.Description, 512, true) || !v.cited("type."+name, typeSnippet(name, t.Description)) {
			return routeSettings{}, false
		}
	}
	seenLinks := make(map[string]bool, len(route.Links))
	for _, name := range route.Links {
		link, exists := schema.Links[name]
		_, from := schema.Types[link.From]
		_, to := schema.Types[link.To]
		if !exists || seenLinks[name] || !from || !to || !draftLinkName.MatchString(name) || !boundedDraftText(link.Description, 512, true) ||
			!v.cited("link."+name, linkSnippet(name, link.From, link.To, link.Description)) {
			return routeSettings{}, false
		}
		seenLinks[name] = true
	}
	return route, true
}

func refusal(code, message string, id *string) (*pb.ReviseResponse, error) {
	return revisionReply(map[string]any{"status": "refused", "findings": []any{map[string]any{"code": code, "item_id": id, "message": message}}, "cards": []any{}})
}

func revisionReply(result map[string]any) (*pb.ReviseResponse, error) {
	raw, err := json.Marshal(result)
	if err != nil {
		return nil, status.Error(codes.Internal, "could not encode the revision")
	}
	return &pb.ReviseResponse{ResultJson: string(raw)}, nil
}

// Revise previews the same deterministic change that Foundry saves on apply.
// It neither reads the source documents again nor opens an inference connection.
func (s *Server) Revise(ctx context.Context, in *pb.ReviseRequest) (*pb.ReviseResponse, error) {
	if s.files == nil {
		return nil, status.Error(codes.Unimplemented, "revision requires the portable draft helper")
	}
	if len(metadata.ValueFromIncomingContext(ctx, "x-foundry-model-key")) != 0 {
		return nil, status.Error(codes.InvalidArgument, "offline revision does not accept a model key")
	}
	if len(in.GetRequestJson()) > 3<<20 {
		return nil, status.Error(codes.ResourceExhausted, "revision request too large")
	}
	var req revisionRequest
	if !strict([]byte(in.GetRequestJson()), &req) || len(req.Edits) == 0 || len(req.Edits) > 100 {
		return nil, status.Error(codes.InvalidArgument, "invalid revision request")
	}
	if len(req.Eval) > 0 && string(req.Eval) != "null" {
		return refusal("Evaluation", "Portable revisions do not evaluate a graph load.", nil)
	}
	if len(req.Origin) > 0 && string(req.Origin) != `"user"` {
		return refusal("EditNotAllowed", "Portable revisions accept only owner edits.", nil)
	}
	var view revisionView
	parent, ok := view.readParent(req.Definition)
	if !ok {
		return refusal("InvalidDefinition", "Expected a completed portable document draft with its original citations.", nil)
	}
	edit := req.Edits[0]
	if len(req.Edits) != 1 || edit.Put == nil || edit.Remove != nil || edit.Put.ID != portableRouteID {
		var id *string
		if edit.Put != nil {
			id = &edit.Put.ID
		} else if edit.Remove != nil {
			id = &edit.Remove.ID
		}
		return refusal("EditNotAllowed", "Only the existing documents extraction route can be revised.", id)
	}
	id := &edit.Put.ID
	if edit.Put.TOML == nil || len(*edit.Put.TOML) > 1<<20 {
		return refusal("InvalidEdit", "Provide one complete extraction route.", id)
	}
	next, ok := readDocumentRoute(*edit.Put.TOML)
	if !ok {
		return refusal("InvalidEdit", "Provide the documents, links and a create boolean for each existing type.", id)
	}
	if !slices.Equal(parent.Documents, next.Documents) || !slices.Equal(parent.Links, next.Links) || len(parent.Create) != len(next.Create) {
		return refusal("EditNotAllowed", "The document set, links and types must match the original route.", id)
	}
	var types []routeType
	for _, name := range slices.Sorted(maps.Keys(parent.Create)) {
		create, exists := next.Create[name]
		if !exists {
			return refusal("EditNotAllowed", "The types must match the original route.", id)
		}
		types = append(types, routeType{name, create})
	}
	if maps.Equal(parent.Create, next.Create) {
		return refusal("InvalidEdit", "Change at least one type's create setting.", id)
	}
	item := view.Draft.Items[portableRouteID]
	item.TOML = documentRoute(parent.Documents[0], parent.Links, types)
	item.Status = "user_edited"
	process := "process"
	item.Basis = &process
	item.Rationale = "The owner revised the type creation settings for this document set."
	view.Draft.Items[portableRouteID] = item
	view.Draft.Rev++
	view.Mappings = draftMappingsHeader + item.TOML
	body, err := json.Marshal(view)
	if err != nil {
		return nil, status.Error(codes.Internal, "could not encode the revised view")
	}
	d := req.Definition
	d.View, d.Mappings = string(body), view.Mappings
	return revisionReply(map[string]any{"status": "revised", "definition": d, "findings": []any{}, "cards": []any{}, "rules": map[string]int{"count": 0, "evaluated": 0}})
}
