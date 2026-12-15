variable "aws_region" {
  description = "AWS region for resources"
  type        = string
}

variable "engine_version" {
  description = "Aurora PostgreSQL version. 15.7 or later can pause at 0 ACUs."
  type        = string
  default     = "15.17"
}

variable "min_capacity" {
  description = "Minimum capacity for Aurora Serverless v2 (in ACUs). 0 pauses the cluster after 5 idle minutes; the next query waits about 15 seconds while it resumes."
  type        = number
  default     = 0.5
}

variable "max_capacity" {
  description = "Maximum capacity for Aurora Serverless v2 (in ACUs)"
  type        = number
  default     = 1
}

variable "name_prefix" {
  description = "Prefix for every resource name. New deployments use \"samruddhi\"; an existing deployment keeps the prefix it was created with (set it in terraform.tfvars)."
  type        = string
  default     = "samruddhi"
}
