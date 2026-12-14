package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"golang.org/x/net/html"
)

const (
	maxHTMLBytes = 5 * 1024 * 1024
	maxPDFBytes  = 25 * 1024 * 1024
	userAgent    = "Mozilla/5.0 (compatible; ClinicLibraryBot/1.0)"
)

var slugRe = regexp.MustCompile(`[^A-Za-z0-9._-]+`)

var skipDomains = map[string]bool{
	"facebook.com": true, "www.facebook.com": true,
	"instagram.com": true, "www.instagram.com": true,
	"twitter.com": true, "www.twitter.com": true, "x.com": true, "www.x.com": true,
	"tiktok.com": true, "www.tiktok.com": true,
	"youtube.com": true, "www.youtube.com": true, "youtu.be": true,
	"linkedin.com": true, "www.linkedin.com": true,
}

var skipExts = []string{
	".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
	".css", ".js", ".woff", ".woff2", ".ttf", ".eot",
	".mp4", ".mp3", ".wav", ".avi", ".mov", ".zip", ".tar", ".gz",
}

var dropTags = map[string]bool{
	"script": true, "style": true, "nav": true, "header": true, "footer": true, "noscript": true,
}

type fetchReq struct {
	URL    string `json:"url"`
	TmpDir string `json:"tmp_dir"`
}

type fetchResp struct {
	Kind         string `json:"kind"`
	Path         string `json:"path,omitempty"`
	Filename     string `json:"filename,omitempty"`
	MediaType    string `json:"media_type,omitempty"`
	NeedsBrowser bool   `json:"needs_browser,omitempty"`
	Error        string `json:"error,omitempty"`
}

func isAllowedURL(rawURL string) error {
	u, err := url.Parse(rawURL)
	if err != nil {
		return fmt.Errorf("invalid URL")
	}
	if u.Scheme != "http" && u.Scheme != "https" || u.Host == "" {
		return fmt.Errorf("URL must be http(s)")
	}
	host := strings.ToLower(u.Hostname())
	if host == "" || host == "localhost" || host == "localhost.localdomain" {
		return fmt.Errorf("localhost not allowed")
	}
	if skipDomains[host] {
		return fmt.Errorf("domain skipped")
	}
	if ip := net.ParseIP(host); ip != nil {
		if ip.IsPrivate() || ip.IsLoopback() || ip.IsLinkLocalUnicast() || ip.IsLinkLocalMulticast() || ip.IsMulticast() || ip.IsUnspecified() {
			return fmt.Errorf("private IP not allowed")
		}
	}
	lowerPath := strings.ToLower(u.Path)
	for _, ext := range skipExts {
		if strings.HasSuffix(lowerPath, ext) {
			return fmt.Errorf("asset extension skipped")
		}
	}
	return nil
}

func slugFilename(rawURL, ext string) string {
	u, err := url.Parse(rawURL)
	if err != nil {
		return "reference" + ext
	}
	raw := strings.Trim(u.Host+u.Path, "/")
	slug := strings.Trim(slugRe.ReplaceAllString(raw, "_"), "_")
	if slug == "" {
		slug = "reference"
	}
	if len(slug) > 90 {
		slug = strings.TrimRight(slug[:90], "_")
	}
	if strings.HasSuffix(strings.ToLower(slug), ext) {
		return slug
	}
	return slug + ext
}

func stripHTML(r io.Reader) string {
	z := html.NewTokenizer(r)
	var parts []string
	skipDepth := 0
	for {
		tt := z.Next()
		switch tt {
		case html.ErrorToken:
			return strings.Join(parts, "\n")
		case html.StartTagToken:
			tn, _ := z.TagName()
			if dropTags[string(tn)] {
				skipDepth++
			}
		case html.EndTagToken:
			tn, _ := z.TagName()
			if dropTags[string(tn)] && skipDepth > 0 {
				skipDepth--
			}
		case html.TextToken:
			if skipDepth == 0 {
				s := strings.TrimSpace(string(z.Text()))
				if s != "" {
					parts = append(parts, s)
				}
			}
		}
	}
}

func handleFetch(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	var req fetchReq
	if err := json.NewDecoder(io.LimitReader(r.Body, 16*1024)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, fetchResp{Error: "invalid json"})
		return
	}
	if err := isAllowedURL(req.URL); err != nil {
		writeJSON(w, http.StatusBadRequest, fetchResp{Error: err.Error()})
		return
	}
	if req.TmpDir == "" {
		writeJSON(w, http.StatusBadRequest, fetchResp{Error: "tmp_dir required"})
		return
	}

	client := &http.Client{Timeout: 15 * time.Second}
	httpReq, err := http.NewRequestWithContext(r.Context(), http.MethodGet, req.URL, nil)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, fetchResp{Error: err.Error()})
		return
	}
	httpReq.Header.Set("User-Agent", userAgent)

	resp, err := client.Do(httpReq)
	if err != nil {
		writeJSON(w, http.StatusBadGateway, fetchResp{Error: err.Error()})
		return
	}
	defer resp.Body.Close()

	if resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusForbidden || resp.StatusCode == http.StatusTooManyRequests {
		writeJSON(w, http.StatusOK, fetchResp{NeedsBrowser: true, Error: fmt.Sprintf("HTTP %d", resp.StatusCode)})
		return
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		writeJSON(w, http.StatusBadGateway, fetchResp{Error: fmt.Sprintf("HTTP %d", resp.StatusCode)})
		return
	}

	ct := strings.ToLower(resp.Header.Get("Content-Type"))
	isPDFHint := strings.Contains(ct, "application/pdf") || strings.HasSuffix(strings.ToLower(req.URL), ".pdf")
	limit := int64(maxHTMLBytes)
	if isPDFHint {
		limit = int64(maxPDFBytes)
	}
	if resp.ContentLength > limit {
		writeJSON(w, http.StatusRequestEntityTooLarge, fetchResp{Error: "response exceeds size cap"})
		return
	}

	rawPath := filepath.Join(req.TmpDir, "download.bin")
	f, err := os.Create(rawPath)
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, fetchResp{Error: err.Error()})
		return
	}
	limited := io.LimitReader(resp.Body, limit+1)
	n, copyErr := io.Copy(f, limited)
	_ = f.Close()
	if copyErr != nil {
		_ = os.Remove(rawPath)
		writeJSON(w, http.StatusBadGateway, fetchResp{Error: copyErr.Error()})
		return
	}
	if n > limit {
		_ = os.Remove(rawPath)
		writeJSON(w, http.StatusRequestEntityTooLarge, fetchResp{Error: "response exceeded size cap"})
		return
	}

	head := make([]byte, 8)
	rf, err := os.Open(rawPath)
	if err != nil {
		_ = os.Remove(rawPath)
		writeJSON(w, http.StatusInternalServerError, fetchResp{Error: err.Error()})
		return
	}
	hn, _ := rf.Read(head)
	_, _ = rf.Seek(0, io.SeekStart)

	if bytes.HasPrefix(head[:hn], []byte("%PDF")) {
		_ = rf.Close()
		filename := slugFilename(req.URL, ".pdf")
		pdfPath := filepath.Join(req.TmpDir, filename)
		if err := os.Rename(rawPath, pdfPath); err != nil {
			_ = os.Remove(rawPath)
			writeJSON(w, http.StatusInternalServerError, fetchResp{Error: err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, fetchResp{
			Kind:      "pdf",
			Path:      pdfPath,
			Filename:  filename,
			MediaType: "application/pdf",
		})
		return
	}

	stripped := stripHTML(rf)
	_ = rf.Close()
	_ = os.Remove(rawPath)

	if strings.TrimSpace(stripped) == "" {
		writeJSON(w, http.StatusOK, fetchResp{NeedsBrowser: true, Error: "empty html text"})
		return
	}

	filename := slugFilename(req.URL, ".txt")
	txtPath := filepath.Join(req.TmpDir, filename)
	if err := os.WriteFile(txtPath, []byte(stripped), 0o600); err != nil {
		writeJSON(w, http.StatusInternalServerError, fetchResp{Error: err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, fetchResp{
		Kind:      "txt",
		Path:      txtPath,
		Filename:  filename,
		MediaType: "text/plain",
	})
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func main() {
	addr := os.Getenv("CRAWLER_BIND")
	if addr == "" {
		addr = "127.0.0.1:8002"
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/health", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
	})
	mux.HandleFunc("/fetch", handleFetch)

	srv := &http.Server{
		Addr:              addr,
		Handler:           mux,
		ReadHeaderTimeout: 5 * time.Second,
	}
	log.Printf("clinic-crawler listening on %s", addr)
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatalf("server error: %v", err)
	}
}
