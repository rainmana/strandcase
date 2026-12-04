// SPDX-License-Identifier: Apache-2.0
// Command strandcase-title-agent serves Foundry titles and optional document drafts on loopback.
package main

import (
	"context"
	"encoding/json"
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
	filesRoot := flag.String("files-root", "", "enable document drafting from the managed Foundry staging root")
	base := flag.String("ollama-url", "http://127.0.0.1:11434", "local Ollama HTTP origin")
	model := flag.String("model", "", "name of an installed local Ollama model (required)")
	probeStart := flag.Bool("probe-on-start", false, "test the local title model and pin its weights before serving")
	probeOnce := flag.Bool("probe-title", false, "test the local title model, print the result as JSON and exit")
	readyFile := flag.String("ready-file", "", "create a private readiness file after -probe-on-start has succeeded and gRPC is bound")
	fromStdin := flag.Bool("title-stdin", false, "read one goal from stdin, print its model-generated title and exit")
	flag.Parse()
	if (*probeStart && *probeOnce) || (*fromStdin && (*probeStart || *probeOnce)) {
		return fmt.Errorf("choose one of -probe-on-start, -probe-title and -title-stdin")
	}
	if *readyFile != "" && !*probeStart {
		return fmt.Errorf("-ready-file requires -probe-on-start")
	}
	if *port == 0 || *port > 65535 || flag.NArg() != 0 {
		return fmt.Errorf("expected a loopback port from 1 to 65535 and no positional arguments")
	}
	agent, err := titleagent.New(*base, *model)
	if err != nil {
		return err
	}
	if *filesRoot != "" {
		files, err := os.OpenRoot(*filesRoot)
		if err != nil {
			return fmt.Errorf("open the Foundry document staging root: %w", err)
		}
		defer files.Close()
		agent.EnableDrafts(files)
	}
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	if *probeStart || *probeOnce {
		result, err := agent.TestTitle(ctx, *probeStart)
		if *probeOnce {
			if err != nil && result.Outcome.Failed == nil {
				return err
			}
			if writeErr := json.NewEncoder(os.Stdout).Encode(result); writeErr != nil {
				return writeErr
			}
			return err
		}
		if err != nil {
			return err
		}
	}
	if *fromStdin {
		text, err := agent.TitleFrom(ctx, os.Stdin)
		if err != nil {
			return err
		}
		_, err = fmt.Fprintln(os.Stdout, text)
		return err
	}
	lis, err := net.Listen("tcp4", net.JoinHostPort("127.0.0.1", strconv.Itoa(int(*port))))
	if err != nil {
		return err
	}
	defer lis.Close()
	srv := grpc.NewServer(grpc.MaxRecvMsgSize(256<<10), grpc.MaxSendMsgSize(4<<20))
	pb.RegisterAgentServer(srv, agent)
	if *readyFile != "" {
		marker, err := os.OpenFile(*readyFile, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			return fmt.Errorf("could not create private readiness file: %w", err)
		}
		defer os.Remove(*readyFile)
		if err := marker.Close(); err != nil {
			return err
		}
	}
	go func() {
		<-ctx.Done()
		deadline := time.AfterFunc(5*time.Second, srv.Stop)
		srv.GracefulStop()
		deadline.Stop()
	}()
	fmt.Fprintf(os.Stderr, "Strandcase Foundry agent listening on %s\n", lis.Addr())
	return srv.Serve(lis)
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
