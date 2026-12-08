variable "region" {
  description = "AWS region. ap-south-1 is Mumbai."
  type        = string
  default     = "ap-south-1"
}

variable "instance_type" {
  description = "x86 only: the CI image is built for linux/amd64."
  type        = string
  default     = "t3.micro"
}

variable "ssh_public_key_path" {
  type    = string
  default = "~/.ssh/id_ed25519.pub"
}

variable "ssh_cidr" {
  description = "CIDR allowed to SSH in. Empty means this machine's current public IP /32."
  type        = string
  default     = ""
}
