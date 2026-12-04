// Test the installed S3 server using Foundry's own client configuration.
package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/s3"
	"github.com/aws/aws-sdk-go-v2/service/s3/types"
	"github.com/helixdb/helix-foundry/backend/local"
)

func main() {
	port := flag.Int("port", 18333, "loopback S3 port")
	flag.Parse()
	if flag.NArg() != 1 || *port < 1 || *port > 65535 {
		fmt.Fprintln(os.Stderr, "usage: check-foundry-s3 [--port PORT] S3_SECRET_FILE")
		os.Exit(2)
	}
	key, err := os.ReadFile(flag.Arg(0))
	if err != nil || len(bytes.TrimSpace(key)) != 64 {
		fmt.Fprintln(os.Stderr, "could not read the workspace S3 credential")
		os.Exit(1)
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	if err := check(ctx, fmt.Sprintf("http://127.0.0.1:%d", *port), strings.TrimSpace(string(key))); err != nil {
		// Errors below name only the failed operation. Signed URLs and headers
		// from an SDK error must not be printed to a CI log.
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Println("Verified authenticated multipart upload, range reads and anonymous denial")
}

func check(ctx context.Context, origin, secret string) (err error) {
	cfg := local.AWSConfig("us-east-1", local.S3{Endpoint: origin, AccessKeyID: "foundry", SecretAccessKey: secret})
	client := s3.NewFromConfig(cfg)
	var suffix [16]byte
	if _, err := rand.Read(suffix[:]); err != nil {
		return errors.New("could not generate the temporary bucket name")
	}
	bucket := aws.String("strandcase-ci-" + hex.EncodeToString(suffix[:]))
	key := aws.String("archive/synthetic-evidence.bin")
	if _, err := client.CreateBucket(ctx, &s3.CreateBucketInput{Bucket: bucket}); err != nil {
		return errors.New("signed CreateBucket failed")
	}
	defer func() {
		cleanup, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		if _, e := client.DeleteBucket(cleanup, &s3.DeleteBucketInput{Bucket: bucket}); e != nil {
			err = errors.Join(err, errors.New("could not remove the temporary bucket"))
		}
	}()
	start, err := client.CreateMultipartUpload(ctx, &s3.CreateMultipartUploadInput{Bucket: bucket, Key: key})
	if err != nil || aws.ToString(start.UploadId) == "" {
		return errors.New("signed CreateMultipartUpload failed")
	}
	completed := false
	defer func() {
		cleanup, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		if completed {
			if _, e := client.DeleteObject(cleanup, &s3.DeleteObjectInput{Bucket: bucket, Key: key}); e != nil {
				err = errors.Join(err, errors.New("could not remove the temporary object"))
			}
		} else if _, e := client.AbortMultipartUpload(cleanup, &s3.AbortMultipartUploadInput{Bucket: bucket, Key: key, UploadId: start.UploadId}); e != nil {
			err = errors.Join(err, errors.New("could not abort the incomplete upload"))
		}
	}()
	// S3 requires five MiB for each part except the last. A nonuniform
	// first part and a distinct tail expose offsets that cross the boundary.
	const boundary = 5 << 20
	content := append(bytes.Repeat([]byte("0123456789abcdef"), boundary/16), []byte("last part\n")...)
	var parts []types.CompletedPart
	for n, part := range [][]byte{content[:boundary], content[boundary:]} {
		number := aws.Int32(int32(n + 1))
		upload, err := client.UploadPart(ctx, &s3.UploadPartInput{
			Bucket: bucket, Key: key, UploadId: start.UploadId, PartNumber: number, Body: bytes.NewReader(part),
		})
		if err != nil || aws.ToString(upload.ETag) == "" {
			return fmt.Errorf("signed UploadPart %d failed", *number)
		}
		parts = append(parts, types.CompletedPart{PartNumber: number, ETag: upload.ETag})
	}
	_, err = client.CompleteMultipartUpload(ctx, &s3.CompleteMultipartUploadInput{
		Bucket: bucket, Key: key, UploadId: start.UploadId, MultipartUpload: &types.CompletedMultipartUpload{Parts: parts},
	})
	if err != nil {
		return errors.New("signed CompleteMultipartUpload failed")
	}
	completed = true
	for _, test := range []struct {
		span *string
		want []byte
	}{
		{nil, content},
		{aws.String(fmt.Sprintf("bytes=%d-%d", boundary-2, boundary+2)), content[boundary-2 : boundary+3]},
	} {
		response, err := client.GetObject(ctx, &s3.GetObjectInput{Bucket: bucket, Key: key, Range: test.span})
		if err != nil {
			return errors.New("signed GetObject failed")
		}
		body, readErr := io.ReadAll(io.LimitReader(response.Body, int64(len(test.want))+1))
		closeErr := response.Body.Close()
		if readErr != nil || closeErr != nil || !bytes.Equal(body, test.want) {
			return errors.New("signed GetObject returned the wrong bytes")
		}
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, origin+"/"+*bucket+"/"+*key, nil)
	if err != nil {
		return errors.New("could not construct an anonymous request")
	}
	res, err := (&http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}).Do(req)
	if err != nil {
		return errors.New("anonymous GetObject did not return an HTTP status")
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusForbidden && res.StatusCode != http.StatusUnauthorized {
		return fmt.Errorf("anonymous GetObject returned HTTP %d", res.StatusCode)
	}
	return nil
}
