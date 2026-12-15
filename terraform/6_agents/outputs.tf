output "sqs_queue_url" {
  description = "URL of the SQS queue for job submission"
  value       = aws_sqs_queue.analysis_jobs.url
}

output "sqs_queue_arn" {
  description = "ARN of the SQS queue"
  value       = aws_sqs_queue.analysis_jobs.arn
}

output "lambda_functions" {
  description = "Names of deployed Lambda functions"
  value = {
    planner    = aws_lambda_function.planner.function_name
    tagger     = aws_lambda_function.tagger.function_name
    reporter   = aws_lambda_function.reporter.function_name
    charter    = aws_lambda_function.charter.function_name
    retirement = aws_lambda_function.retirement.function_name
    compliance = aws_lambda_function.compliance.function_name
  }
}

output "setup_instructions" {
  description = "Instructions for testing the agents"
  value       = <<-EOT
    
    ✅ Agent infrastructure deployed successfully!
    
    Lambda Functions:
    - Planner (Orchestrator): ${aws_lambda_function.planner.function_name}
    - Tagger: ${aws_lambda_function.tagger.function_name}
    - Reporter: ${aws_lambda_function.reporter.function_name}
    - Charter: ${aws_lambda_function.charter.function_name}
    - Retirement: ${aws_lambda_function.retirement.function_name}
    - Compliance: ${aws_lambda_function.compliance.function_name}
    
    SQS Queue: ${aws_sqs_queue.analysis_jobs.name}
    
    To change an agent: run "uv run package_docker.py" in backend/<agent>,
    then plan and apply here again (the packages are too big to upload directly).
    
    To test the system:
    1. Put the queue URL in .env as SQS_QUEUE_URL
    
    2. Run the end-to-end check:
       cd backend/evals
       uv run e2e_analysis.py
    
    3. Monitor progress in CloudWatch Logs:
       - /aws/lambda/${var.name_prefix}-planner
       - /aws/lambda/${var.name_prefix}-tagger
       - /aws/lambda/${var.name_prefix}-reporter
       - /aws/lambda/${var.name_prefix}-charter
       - /aws/lambda/${var.name_prefix}-retirement
       - /aws/lambda/${var.name_prefix}-compliance
    
    Bedrock Model: ${var.bedrock_model_id}
    Region: ${var.bedrock_region}
  EOT
}