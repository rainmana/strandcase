// Modified by Strandcase contributors to share MCP confirmation checks across storage engines.

package directory

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"database/sql"
	"encoding/hex"
	"errors"
	"time"

	"github.com/helixdb/helix-foundry/backend/integration"
	"github.com/helixdb/helix-foundry/backend/pkg/id"
	"github.com/helixdb/helix-foundry/backend/ports"
	"github.com/helixdb/helix-foundry/backend/store"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

// Confirmations persists local MCP confirmations, separately from hosted migrations.
type Confirmations struct{ Store *Store }

// Each backend must verify and spend a confirmation atomically. Only the
// digest crosses the storage boundary when a confirmation is prepared.
type confirmationStore interface {
	save(context.Context, string, confirmationRecord, time.Time) error
	consume(context.Context, string, integration.ConfirmationBinding) error
}

type confirmationRecord struct {
	hash, owner, operation, target, audience, payload string
}

type mysqlConfirmations struct{ db *sql.DB }

// errConfirmationMismatch is a confirmation that isn't the one this call needs: FailedPrecondition,
// as hosted answers, so the agent keeps its message and prepares again. PermissionDenied or
// NotFound would reach it as a bare not_found, which reads as a wrong ontology or workspace id.
var errConfirmationMismatch = status.Error(codes.FailedPrecondition, "confirmation does not match; prepare it again with the same operation, target and payload")

func confirmationOwner(ctx context.Context) (string, error) {
	a, ok := ports.ActorFrom(ctx)
	if !ok || a.UserID == "" {
		return "", status.Error(codes.Unauthenticated, "owner authentication required")
	}
	return a.UserID, nil
}

func (c Confirmations) Prepare(ctx context.Context, b integration.ConfirmationBinding) (integration.Confirmation, error) {
	owner, err := confirmationOwner(ctx)
	if err != nil {
		return integration.Confirmation{}, err
	}
	if b.Operation == "" || len(b.Operation) > 128 || b.Target == "" || len(b.Target) > 255 || b.Audience == "" || len(b.Audience) > 255 || len(b.PayloadHash) != 64 {
		return integration.Confirmation{}, status.Error(codes.InvalidArgument, "invalid confirmation binding")
	}
	secret := make([]byte, 32)
	if _, err := rand.Read(secret); err != nil {
		return integration.Confirmation{}, err
	}
	out := integration.Confirmation{ID: id.New(), Token: "hlxc_" + hex.EncodeToString(secret), ExpiresAt: time.Now().UTC().Add(5 * time.Minute)}
	hash := sha256.Sum256([]byte(out.Token))
	record := confirmationRecord{
		hash: hex.EncodeToString(hash[:]), owner: owner, operation: b.Operation,
		target: b.Target, audience: b.Audience, payload: b.PayloadHash,
	}
	if err := c.Store.confirmations.save(ctx, out.ID, record, out.ExpiresAt); err != nil {
		return integration.Confirmation{}, err
	}
	return out, nil
}

func (c Confirmations) Consume(ctx context.Context, b integration.ConfirmationBinding) error {
	owner, err := confirmationOwner(ctx)
	if err != nil {
		return err
	}
	return c.Store.confirmations.consume(ctx, owner, b)
}

func (r confirmationRecord) insert(ctx context.Context, db store.Executor, id string, expires any) error {
	_, err := db.ExecContext(ctx, `INSERT INTO foundry_local_mcp_confirmations
 (id, token_hash, owner_id, operation, target, audience, payload_hash, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		id, r.hash, r.owner, r.operation, r.target, r.audience, r.payload, expires)
	return err
}

const (
	purgeConfirmations = `DELETE FROM foundry_local_mcp_confirmations WHERE expires_at < ?`
	selectConfirmation = `SELECT token_hash, owner_id, operation, target, audience, payload_hash, expires_at, consumed_at
 FROM foundry_local_mcp_confirmations WHERE id = ?`
)

func (r *confirmationRecord) scan(row scanner, expires, consumed any) error {
	err := row.Scan(&r.hash, &r.owner, &r.operation, &r.target, &r.audience, &r.payload, expires, consumed)
	if errors.Is(err, sql.ErrNoRows) {
		return errConfirmationMismatch
	}
	return err
}

var errConfirmationSpent = status.Error(codes.AlreadyExists, "confirmation is already consumed; read the operation's state before trying again")

func (r confirmationRecord) check(owner string, b integration.ConfirmationBinding, expires time.Time, consumed bool) error {
	got := sha256.Sum256([]byte(b.Token))
	if subtle.ConstantTimeCompare([]byte(r.hash), []byte(hex.EncodeToString(got[:]))) != 1 || r.owner != owner || r.operation != b.Operation || r.target != b.Target || r.audience != b.Audience || r.payload != b.PayloadHash {
		return errConfirmationMismatch
	}
	if consumed {
		return errConfirmationSpent
	}
	if !time.Now().UTC().Before(expires) {
		return status.Error(codes.FailedPrecondition, "confirmation is expired")
	}
	return nil
}

func (c mysqlConfirmations) save(ctx context.Context, id string, record confirmationRecord, expires time.Time) error {
	if err := record.insert(ctx, c.db, id, expires); err != nil {
		return err
	}
	// Bound retention independently of process restarts; no live confirmation is purged.
	_, _ = c.db.ExecContext(ctx, purgeConfirmations, time.Now().UTC().Add(-24*time.Hour))
	return nil
}

func (c mysqlConfirmations) consume(ctx context.Context, owner string, b integration.ConfirmationBinding) error {
	tx, err := c.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback() }()
	var record confirmationRecord
	var expires time.Time
	var consumed sql.NullTime
	if err := record.scan(tx.QueryRowContext(ctx, selectConfirmation+" FOR UPDATE", b.ID), &expires, &consumed); err != nil {
		return err
	}
	if err := record.check(owner, b, expires, consumed.Valid); err != nil {
		return err
	}
	if _, err := tx.ExecContext(ctx, `UPDATE foundry_local_mcp_confirmations SET consumed_at = ? WHERE id = ?`, time.Now().UTC(), b.ID); err != nil {
		return err
	}
	return tx.Commit()
}

// OntologyWorkspace is used only after owner authentication. The normal API
// authorization still checks the resolved workspace and ontology on each call.
func (s *Store) OntologyWorkspace(ctx context.Context, ontologyID string) (string, error) {
	var workspaceID string
	err := s.db.QueryRowContext(ctx, `SELECT workspace_id FROM foundry_ontologies WHERE id = ? AND deleted_at IS NULL`, ontologyID).Scan(&workspaceID)
	if errors.Is(err, sql.ErrNoRows) {
		return "", status.Error(codes.NotFound, "ontology not found")
	}
	return workspaceID, err
}
