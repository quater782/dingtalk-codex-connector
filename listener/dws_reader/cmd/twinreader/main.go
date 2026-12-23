// Serial DWS read adapter. No external listener, raw command line or write verbs.
package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"github.com/DingTalk-Real-AI/dingtalk-workspace-cli/internal/app"
	"github.com/DingTalk-Real-AI/dingtalk-workspace-cli/pkg/cli"
	"io"
	"os"
	"regexp"
	"strconv"
	"strings"
)

type request struct {
	ID, Limit  int
	Op, Target string
}
type response struct {
	ID, Code int
	Out, Err []byte
}

var valid = regexp.MustCompile("^[a-zA-Z0-9_+/=:][a-zA-Z0-9_+/=:.@-]{0,511}$")

func (q request) args() []string {
	if q.Op == "at" {
		return []string{"chat", "+at-me", "--days", "1", "--limit", "100", "--no-reactions"}
	}
	if !valid.MatchString(q.Target) {
		return nil
	}
	switch q.Op {
	case "group", "open-dingtalk-id":
		if q.Limit >= 1 && q.Limit <= 100 {
			return []string{"chat", "+chat-messages", "--" + q.Op, q.Target, "--limit", strconv.Itoa(q.Limit), "--no-reactions"}
		}
	case "get":
		return []string{"chat", "+messages-mget", "--msg-ids", q.Target, "--no-reactions", "--no-threads"}
	case "fetch", "inspect", "version-list":
		return []string{"doc", "+" + q.Op, "--node", q.Target}
	}
	return nil
}

func capture() (*os.File, <-chan []byte) {
	r, w, err := os.Pipe()
	if err != nil {
		panic(err)
	}
	done := make(chan []byte, 1)
	go func() {
		defer r.Close()
		b, err := io.ReadAll(io.LimitReader(r, 8<<20))
		if err != nil || len(b) >= 8<<20 {
			os.Exit(3)
		}
		done <- bytes.TrimSpace(b)
	}()
	return w, done
}

func call(id int, args []string) response {
	saved, stdout, stderr := os.Args, os.Stdout, os.Stderr
	out, a := capture()
	err, b := capture()
	os.Args = append([]string{"dws"}, args...)
	os.Stdout, os.Stderr = out, err
	code := app.ExecuteSerialQuery()
	out.Close()
	err.Close()
	os.Args, os.Stdout, os.Stderr = saved, stdout, stderr
	return response{id, code, <-a, <-b}
}

func main() {
	if len(os.Args) != 2 || os.Args[1] == "" || strings.HasPrefix(os.Args[1], "-") {
		os.Exit(2)
	}
	profile := os.Args[1]
	cli.SetVersion("1.0.72", "twin-readonly", "94040e17038a6b5192bb4c97e52850529875e3e7")
	sc := bufio.NewScanner(os.Stdin)
	enc := json.NewEncoder(os.Stdout)
	for sc.Scan() {
		var q request
		if json.Unmarshal(sc.Bytes(), &q) != nil || q.ID <= 0 {
			os.Exit(2)
		}
		args := q.args()
		if args == nil {
			os.Exit(2)
		}
		if enc.Encode(call(q.ID, append(args, "--profile", profile, "--format", "json"))) != nil {
			return
		}
	}
}
