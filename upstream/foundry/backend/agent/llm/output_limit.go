// SPDX-License-Identifier: Apache-2.0
package llm

import (
	"errors"
	"net/http"
	"strings"
	"unicode"

	"github.com/openai/openai-go/v3"
)

// ErrOutputLimit means the endpoint refused the output-token parameter used
// to bound Founder's cost before a call. The model cannot be called uncapped.
var ErrOutputLimit = errors.New("the provider rejected the required output-token limit; choose a model or API that supports an output-token limit")

func rejectsOutputParameter(err error, field string) bool {
	var api *openai.Error
	if !errors.As(err, &api) || (api.StatusCode != http.StatusBadRequest && api.StatusCode != http.StatusUnprocessableEntity) {
		return false
	}
	if api.Param != "" && api.Param != field {
		return false
	}
	// Compatible endpoints may omit param or quote the field in different ways.
	words := strings.FieldsFunc(strings.ToLower(api.Message), func(r rune) bool { return !unicode.IsLetter(r) && !unicode.IsDigit(r) && r != '_' })
	message := " " + strings.Join(words, " ") + " "
	switch api.Code {
	case "unsupported_parameter", "unknown_parameter", "unrecognized_parameter":
		if api.Param == field {
			return true
		}
		fallthrough
	case "", "invalid_request_error", "invalid_parameter", "invalid_value", "unsupported_value", "validation_error":
		if api.Param == field && message == " extra inputs are not permitted " {
			return true
		}
		for _, phrase := range []string{
			field + " is not supported", "does not support " + field, "does not support specifying " + field,
			"unsupported parameter " + field, "unknown parameter " + field, "unrecognized request argument supplied " + field,
			"unrecognized parameter " + field, "unexpected keyword argument " + field,
		} {
			if strings.Contains(message, " "+phrase+" ") {
				return true
			}
		}
	}
	return false
}
