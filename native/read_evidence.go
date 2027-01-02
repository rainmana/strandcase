// SPDX-License-Identifier: Apache-2.0
// Optional smoke test client. Build from upstream/foundry/backend to reuse Foundry's generated types.
package main

import (
	"context"
	"fmt"
	"io"
	"log"
	"os"
	"strconv"
	"time"

	pb "github.com/helixdb/helix-foundry/backend/pb/gen/go/ontology_agent/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
)

func check(err error) {
	if err != nil {
		log.Fatal(err)
	}
}

func main() {
	if len(os.Args) != 2 {
		log.Fatal("supply the loopback agent port")
	}
	port, err := strconv.ParseUint(os.Args[1], 10, 16)
	check(err)
	data, err := io.ReadAll(os.Stdin)
	check(err)
	conn, err := grpc.NewClient(fmt.Sprintf("127.0.0.1:%d", port), grpc.WithTransportCredentials(insecure.NewCredentials()), grpc.WithNoProxy())
	check(err)
	defer conn.Close()
	client := pb.NewAgentClient(conn)
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	info, err := client.GetInfo(ctx, &pb.GetInfoRequest{}, grpc.WaitForReady(true))
	check(err)
	if info.ContractVersion != "4.35.0" {
		log.Fatalf("unexpected contract %s", info.ContractVersion)
	}
	out, err := client.Read(ctx, &pb.ReadRequest{RequestJson: string(data)})
	check(err)
	fmt.Println(out.ResultJson)
}
