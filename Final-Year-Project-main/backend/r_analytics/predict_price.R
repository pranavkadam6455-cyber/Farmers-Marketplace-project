# ==============================================================================
# FIMS Single-Item Price Prediction Script in R
# Usage: Rscript predict_price.R <Commodity> <State> <MinPrice> <MaxPrice>
# Outputs a single-line JSON object to stdout.
# ==============================================================================

args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 4) {
  cat('{"success": false, "error": "Usage: Rscript predict_price.R <Commodity> <State> <MinPrice> <MaxPrice>"}\n')
  quit(status = 1)
}

commodity <- args[1]
state <- args[2]
min_price <- suppressWarnings(as.numeric(args[3]))
max_price <- suppressWarnings(as.numeric(args[4]))

if (is.na(min_price) || is.na(max_price)) {
  cat('{"success": false, "error": "Invalid numeric min/max price"}\n')
  quit(status = 1)
}

file_arg <- grep("^--file=", commandArgs(trailingOnly = FALSE), value = TRUE)
script_dir <- if (length(file_arg) > 0) dirname(sub("^--file=", "", file_arg[1])) else getwd()
rds_path <- file.path(script_dir, "r_price_model.rds")

if (file.exists(rds_path)) {
  bundle <- readRDS(rds_path)
  comm_val <- if (commodity %in% bundle$top_comm) commodity else "Other"
  state_val <- if (state %in% bundle$top_state) state else "Other"

  newdata <- data.frame(
    MinPrice = min_price,
    MaxPrice = max_price,
    CommGroup = factor(comm_val, levels = c(bundle$top_comm, "Other")),
    StateGroup = factor(state_val, levels = c(bundle$top_state, "Other"))
  )

  pred <- as.numeric(predict(bundle$model, newdata = newdata)[1])
  pred <- max(min_price, min(max_price * 1.15, pred))
  cat(sprintf('{"success": true, "predicted_price": %.2f, "engine": "r_linear_regression_rds"}\n', pred))
} else {
  # Weighted statistical estimator in Base R when RDS model hasn't been trained yet
  pred <- 0.42 * min_price + 0.58 * max_price
  cat(sprintf('{"success": true, "predicted_price": %.2f, "engine": "r_statistical_estimator"}\n', pred))
}
