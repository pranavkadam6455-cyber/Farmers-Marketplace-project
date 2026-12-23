# ==============================================================================
# FIMS Data Science Statistical Testing, Regression Diagnostics & R Clustering
# Performs:
#   1. Exploratory summary & IQR outlier analysis
#   2. One-way ANOVA & Kruskal-Wallis tests across top States
#   3. Multiple Linear Regression (lm) with diagnostic residual plots
#   4. Unsupervised K-Means clustering + PCA projection in Base R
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

df <- read.csv(data_path, stringsAsFactors = FALSE, check.names = FALSE)
df$`Min Price` <- as.numeric(df$`Min Price`)
df$`Max Price` <- as.numeric(df$`Max Price`)
df$`Modal Price` <- as.numeric(df$`Modal Price`)
df <- na.omit(df)
df <- df[df$`Min Price` <= df$`Max Price` & df$`Modal Price` > 0, ]

df$Spread <- df$`Max Price` - df$`Min Price`
df$VolatilityPct <- (df$Spread / df$`Modal Price`) * 100

# 1. Statistical Hypothesis Testing (Top 5 States)
top_states <- names(sort(table(df$State), decreasing = TRUE))[1:5]
sub_state <- df[df$State %in% top_states, ]
sub_state$StateFactor <- factor(sub_state$State)

aov_fit <- aov(`Modal Price` ~ StateFactor, data = sub_state)
aov_sum <- summary(aov_fit)[[1]]
f_val <- as.numeric(aov_sum[["F value"]][1])
p_val <- as.numeric(aov_sum[["Pr(>F)"]][1])

kw_res <- kruskal.test(`Modal Price` ~ StateFactor, data = sub_state)

# 2. Pure-Market Regression Diagnostics in R (without Min/Max leakage)
top_comm <- names(sort(table(df$Commodity), decreasing = TRUE))[1:30]
top_st <- names(sort(table(df$State), decreasing = TRUE))[1:20]
df$CommGrp <- factor(ifelse(df$Commodity %in% top_comm, df$Commodity, "Other"))
df$StateGrp <- factor(ifelse(df$State %in% top_st, df$State, "Other"))
df$GradeGrp <- factor(df$Grade)

set.seed(42)
idx <- sample(seq_len(nrow(df)), size = floor(0.8 * nrow(df)))
train_d <- df[idx, ]
test_d <- df[-idx, ]

lm_market <- lm(`Modal Price` ~ CommGrp + StateGrp + GradeGrp, data = train_d)
preds <- predict(lm_market, newdata = test_d)
mae_r <- mean(abs(test_d$`Modal Price` - preds))
rmse_r <- sqrt(mean((test_d$`Modal Price` - preds)^2))
r2_r <- 1 - sum((test_d$`Modal Price` - preds)^2) / sum((test_d$`Modal Price` - mean(test_d$`Modal Price`))^2)

png(file.path(graphs_dir, "r_diagnostics.png"), width = 950, height = 480, res = 120)
par(mfrow = c(1, 2))
plot(fitted(lm_market), resid(lm_market), pch = 16, cex = 0.4, col = rgb(27/255, 138/255, 62/255, 0.3),
     main = "R LM Residuals vs Fitted", xlab = "Fitted Modal Price", ylab = "Residuals")
abline(h = 0, col = "#dc2626", lty = 2)
qqnorm(resid(lm_market)[1:min(2000, nrow(train_d))], pch = 16, cex = 0.5, col = "#1b8a3e", main = "Normal Q-Q Plot (Sample)")
qqline(resid(lm_market)[1:min(2000, nrow(train_d))], col = "#dc2626", lwd = 2)
dev.off()

# 3. Commodity Clustering + PCA in Base R
comm_counts <- table(df$Commodity)
keep_comm <- names(comm_counts[comm_counts >= 10])
agg_d <- aggregate(cbind(`Modal Price`, Spread, VolatilityPct) ~ Commodity, data = df[df$Commodity %in% keep_comm, ], FUN = mean)
agg_d$Observations <- as.numeric(comm_counts[agg_d$Commodity])

feat_mat <- scale(agg_d[, c("Modal Price", "Spread", "VolatilityPct", "Observations")])
set.seed(42)
km <- kmeans(feat_mat, centers = 3, nstart = 15)
pca_res <- prcomp(feat_mat)

png(file.path(graphs_dir, "r_clusters_pca.png"), width = 760, height = 480, res = 120)
plot(pca_res$x[, 1], pca_res$x[, 2], col = c("#1b8a3e", "#d97706", "#2563eb")[km$cluster],
     pch = 19, cex = 1.1, main = "R K-Means Commodity Segmentation (PCA)", xlab = "PC1", ylab = "PC2")
legend("topright", legend = paste("Cluster", 1:3), col = c("#1b8a3e", "#d97706", "#2563eb"), pch = 19, bty = "n")
dev.off()

json_out <- sprintf(
  '{\n  "anova_f": %.2f,\n  "anova_p": %.6g,\n  "kruskal_h": %.2f,\n  "kruskal_p": %.6g,\n  "r_market_lm_mae": %.2f,\n  "r_market_lm_rmse": %.2f,\n  "r_market_lm_r2": %.4f,\n  "r_clusters": 3\n}\n',
  f_val, p_val, as.numeric(kw_res$statistic), as.numeric(kw_res$p.value), mae_r, rmse_r, r2_r
)
writeLines(json_out, file.path(script_dir, "r_ds_summary.json"))
cat("R Data Science script completed successfully.\n")
