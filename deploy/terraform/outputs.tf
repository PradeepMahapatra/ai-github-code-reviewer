output "public_ip" {
  value = aws_eip.app.public_ip
}

# sslip.io resolves a-b-c-d.sslip.io to a.b.c.d, so no domain purchase is needed for HTTPS.
output "hostname" {
  value = "${replace(aws_eip.app.public_ip, ".", "-")}.sslip.io"
}

output "webhook_url" {
  value = "https://${replace(aws_eip.app.public_ip, ".", "-")}.sslip.io/webhook"
}

output "ssh" {
  value = "ssh ubuntu@${aws_eip.app.public_ip}"
}
