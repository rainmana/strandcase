// SPDX-License-Identifier: Apache-2.0
// Command strandcase-title-agent serves Foundry generation titles on loopback.
package main

import (
	"context"
	"flag"
	"fmt"
	"net"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"github.com/helixdb/helix-foundry/backend/cmd/strandcase-agent/titleagent"
	pb "github.com/helixdb/helix-foundry/backend/pb/gen/go/ontology_agent/v1"
	"google.golang.org/grpc"
)

func run() error {
	port := flag.Uint("port", 50052, "local gRPC port for Foundry titles")
	base := flag.String("ollama-url", "http://127.0.0.1:11434", "local Ollama HTTP origin")
	model := flag.String("model", "", "name of an installed local Ollama model (required)")
	flag.Parse()
	if *port == 0 || *port > 65535 || flag.NArg() != 0 {
		return fmt.Errorf("expected a loopback port from 1 to 65535 and no positional arguments")
	}
	agent, err := titleagent.New(*base, *model)
	if err != nil {
		return err
	}
	lis, err := net.Listen("tcp4", net.JoinHostPort("127.0.0.1", strconv.Itoa(int(*port))))
	if err != nil {
		return err
	}
	defer lis.Close()
	srv := grpc.NewServer(grpc.MaxRecvMsgSize(256<<10), grpc.MaxSendMsgSize(4<<20))
	pb.RegisterAgentServer(srv, agent)
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	go func() {
		<-ctx.Done()
		deadline := time.AfterFunc(5*time.Second, srv.Stop)
		srv.GracefulStop()
		deadline.Stop()
	}()
	fmt.Fprintf(os.Stderr, "Strandcase Foundry title service listening on %s\n", lis.Addr())
	return srv.Serve(lis)
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
