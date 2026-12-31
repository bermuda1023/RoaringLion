{{/*
Image reference from a values block with repository and tag.
The tag is required and "latest" is refused, so a release always names what it runs.
*/}}
{{- define "roaringlion.image" -}}
{{- $tag := required (printf "%s.image.tag is required: set a released version, there is no default" .name) .image.tag | toString -}}
{{- if or (eq $tag "latest") (hasPrefix "latest@" $tag) -}}
{{- fail (printf "%s.image.tag must not be latest: set a released version" .name) -}}
{{- end -}}
{{- printf "%s:%s" .image.repository $tag -}}
{{- end -}}
