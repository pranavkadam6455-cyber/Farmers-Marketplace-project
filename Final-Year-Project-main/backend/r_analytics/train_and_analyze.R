# ==============================================================================
# FIMS Market Price Training, Statistical Analysis & Visualization in R
# Reads APMC agricultural commodity data, fits a regression model, exports
# summary JSON for the Python dashboard, and generates high-res PNG charts.
# ==============================================================================

args <- commandArgs(trailingOnly = FALSE)
file_arg <- grep("^--file=", args, value = TRUE)
script_dir <- if (length(file_arg) > 0) dirname(sub("^--file=", "", file_arg[1])) else getwd()
root_dir <- normalizePath(file.path(script_dir, "..", ".."), winslash = "/", mustWork = FALSE)

data_path <- file.path(root_dir, "data", "Price_Agriculture_commodities_Week.csv")
if (!file.exists(data_path)) {
  data_path <- file.path(root_dir, "backend", "ml", "data.csv")
}

graphs_dir <- file.path(root_dir, "static", "graphs")
dir.create(graphs_dir, recursive = TRUE, showWarnings = FALSE)

cat("Loading dataset from:", data_path, "\n")
df <- read.csv(data_path, stringsAsFactors = FALSE, check.names = FALSE)
df <- df[, c("Commodity", "State", "Min Price", "Max Price", "Modal Price")]
df <- na.omit(df)

df$`Min Price` <- as.numeric(df$`Min Price`)
df$`Max Price` <- as.numeric(df$`Max Price`)
df$`Modal Price` <- as.numeric(df$`Modal Price`)
df <- na.omit(df)

cat("Dataset rows after cleaning:", nrow(df), "\n")

# ------------------------------------------------------------------------------
# 1. Generate Statistical Plots (Base R Graphics -> High-Res PNG)
# ------------------------------------------------------------------------------
png(file.path(graphs_dir, "price_distribution.png"), width = 900, height = 520, res = 120)
modal_trimmed <- df$`Modal Price`[df$`Modal Price` <= quantile(df$`Modal Price`, 0.98)]
hist(
  modal_trimmed,
  breaks = 45,
  col = "#1b8a3e",
  border = "#ffffff",
  main = "R Analysis: Distribution of Modal Commodity Prices (98th Pct)",
  xlab = "Modal Price (INR / Quintal)",
  ylab = "Market Records"
)
abline(v = mean(df$`Modal Price`), col = "#d97706", lwd = 2, lty = 2)
legend("topright", legend = c(sprintf("Mean: %.0f INR", mean(df$`Modal Price`))), col = "#d97706", lty = 2, lwd = 2, bty = "n")
dev.off()

png(file.path(graphs_dir, "top_crops.png"), width = 950, height = 560, res = 120)
top_tab <- sort(table(df$Commodity), decreasing = TRUE)[1:min(10, length(unique(df$Commodity)))]
par(mar = c(5, 11, 4, 2))
barplot(
  rev(top_tab),
  horiz = TRUE,
  las = 1,
  col = "#40bf6a",
  border = NA,
  main = "R Analysis: Top 10 Commodities by Market Observations",
  xlab = "Observation Count"
)
dev.off()

png(file.path(graphs_dir, "min_max_relation.png"), width = 900, height = 520, res = 120)
sample_idx <- seq_len(min(3000, nrow(df)))
plot(
  df$`Min Price`[sample_idx],
  df$`Max Price`[sample_idx],
  pch = 16,
  cex = 0.6,
  col = rgb(27/255, 138/255, 62/255, 0.35),
  main = "R Analysis: Min Price vs Max Price Correlation",
  xlab = "Min Price (INR / Quintal)",
  ylab = "Max Price (INR / Quintal)"
)
abline(lm(`Max Price` ~ `Min Price`, data = df), col = "#dc2626", lwd = 2)
dev.off()

# ------------------------------------------------------------------------------
# 2. Fit Linear Regression Price Model in R (with optional RandomForest)
# ------------------------------------------------------------------------------
set.seed(42)
n <- nrow(df)
train_idx <- sample(seq_len(n), size = floor(0.8 * n))
train_df <- df[train_idx, ]
test_df <- df[-train_idx, ]

# Keep top commodities/states as explicit factors and group rare levels into "Other"
top_comm <- names(sort(table(train_df$Commodity), decreasing = TRUE))[1:min(40, length(unique(train_df$Commodity)))]
top_state <- names(sort(table(train_df$State), decreasing = TRUE))[1:min(25, length(unique(train_df$State)))]

prepare_features <- function(d) {
  d$CommGroup <- factor(ifelse(d$Commodity %in% top_comm, d$Commodity, "Other"), levels = c(top_comm, "Other"))
  d$StateGroup <- factor(ifelse(d$State %in% top_state, d$State, "Other"), levels = c(top_state, "Other"))
  d$MinPrice <- d$`Min Price`
  d$MaxPrice <- d$`Max Price`
  d$ModalPrice <- d$`Modal Price`
  d
}

train_prep <- prepare_features(train_df)
test_prep <- prepare_features(test_df)

r_lm <- lm(ModalPrice ~ MinPrice + MaxPrice + CommGroup + StateGroup, data = train_prep)
preds <- predict(r_lm, newdata = test_prep)
mae <- mean(abs(test_prep$ModalPrice - preds))
ss_res <- sum((test_prep$ModalPrice - preds)^2)
ss_tot <- sum((test_prep$ModalPrice - mean(test_prep$ModalPrice))^2)
r2 <- 1 - (ss_res / ss_tot)

cat(sprintf("R LM Evaluation -> MAE: %.2f | R2: %.4f\n", mae, r2))

model_bundle <- list(
  model = r_lm,
  top_comm = top_comm,
  top_state = top_state,
  mae = mae,
  r2 = r2
)
saveRDS(model_bundle, file.path(script_dir, "r_price_model.rds"))

# ------------------------------------------------------------------------------
# 3. Export JSON Summary for Python Dashboard (pure Base R string writer)
# ------------------------------------------------------------------------------
state_agg <- aggregate(`Modal Price` ~ State, data = df, FUN = function(x) c(count = length(x), mean = mean(x)))
state_df <- data.frame(
  State = state_agg$State,
  count = state_agg$`Modal Price`[, "count"],
  mean = state_agg$`Modal Price`[, "mean"],
  stringsAsFactors = FALSE
)
state_df <- state_df[order(-state_df$count), ]
top_states <- head(state_df, 6)

escape_json <- function(s) {
  s <- gsub("\\\\", "\\\\\\\\", s)
  s <- gsub("\"", "\\\\\"", s)
  s
}

state_entries <- vapply(seq_len(nrow(top_states)), function(i) {
  sprintf(
    '{"state": "%s", "records": %d, "avg_price": %.2f}',
    escape_json(top_states$State[i]),
    as.integer(top_states$count[i]),
    as.numeric(top_states$mean[i])
  )
}, character(1))

json_text <- sprintf(
  '{\n  "rows": %d,\n  "commodities_count": %d,\n  "states_count": %d,\n  "avg_modal": %.2f,\n  "median_modal": %.2f,\n  "min_max_corr": %.4f,\n  "r_model_mae": %.2f,\n  "r_model_r2": %.4f,\n  "top_states": [\n    %s\n  ]\n}\n',
  nrow(df),
  length(unique(df$Commodity)),
  length(unique(df$State)),
  mean(df$`Modal Price`),
  median(df$`Modal Price`),
  cor(df$`Min Price`, df$`Max Price`),
  mae,
  r2,
  paste(state_entries, collapse = ",\n    ")
)

writeLines(json_text, file.path(script_dir, "market_summary.json"))
cat("R market_summary.json and charts generated successfully.\n")
