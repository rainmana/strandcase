// Smoke client for the FoundryRead service in an actual Strandcase workspace.
package main

import (
	"context"
	"fmt"
	"os"

	"github.com/helixdb/helix-foundry/backend/ontologygen"
	read "github.com/helixdb/helix-foundry/backend/pb/gen/go/helix/foundryread/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
)

func main() {
	if len(os.Args) != 3 {
		fmt.Fprintln(os.Stderr, "expected workspace ID and synthetic goal")
		os.Exit(2)
	}
	conn, err := grpc.NewClient("127.0.0.1:50068", grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	defer conn.Close()
	ctx, cancel := context.WithTimeout(context.Background(), ontologygen.TitleTimeout)
	defer cancel()
	result, err := read.NewFoundryReadClient(conn).Title(ctx, &read.TitleRequest{
		WorkspaceId: os.Args[1], GenerationId: "strandcase-title-smoke", Goal: os.Args[2],
	})
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Print(result.GetText())
}
