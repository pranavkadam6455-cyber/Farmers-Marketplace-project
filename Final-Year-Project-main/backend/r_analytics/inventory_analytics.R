# ==============================================================================
# FIMS Live Inventory & Sales Intelligence Script in R
# Reads snapshot_products.csv and snapshot_orders.csv exported by Python,
# computes demand forecasts & reorder status, and plots charts to static/graphs/.
# ==============================================================================

args <- commandArgs(trailingOnly = FALSE)
file_arg <- grep("^--file=", args, value = TRUE)
script_dir <- if (length(file_arg) > 0) dirname(sub("^--file=", "", file_arg[1])) else getwd()
root_dir <- normalizePath(file.path(script_dir, "..", ".."), winslash = "/", mustWork = FALSE)

prod_csv <- file.path(script_dir, "snapshot_products.csv")
ord_csv <- file.path(script_dir, "snapshot_orders.csv")
graphs_dir <- file.path(root_dir, "static", "graphs")
dir.create(graphs_dir, recursive = TRUE, showWarnings = FALSE)

if (!file.exists(prod_csv) || !file.exists(ord_csv)) {
  cat("Snapshot CSV files missing; skipping R inventory analytics.\n")
  quit(status = 0)
}

products <- read.csv(prod_csv, stringsAsFactors = FALSE)
orders <- read.csv(ord_csv, stringsAsFactors = FALSE)

# 1. Category Revenue Chart
cats <- c("Fruit", "Vegetable", "Dairy Product", "Pulses", "Cereals", "Grains", "Spice & Herbs")
cat_totals <- setNames(rep(0, length(cats)), cats)

active_orders <- orders[orders$delivery_status != "cancelled", ]
if (nrow(active_orders) > 0) {
  for (c_name in cats) {
    sub_df <- active_orders[active_orders$category == c_name, ]
    if (nrow(sub_df) > 0) {
      cat_totals[c_name] <- sum(as.numeric(sub_df$line_total), na.rm = TRUE)
    }
  }
}

png(file.path(graphs_dir, "category_sales.png"), width = 880, height = 480, res = 120)
barplot(
  cat_totals,
  col = c("#e11d48", "#1b8a3e", "#0284c7", "#d97706", "#ca8a04", "#65a30d", "#dc2626"),
  border = NA,
  las = 2,
  main = "R Analytics: Revenue by Product Category (INR)",
  ylab = "Total Revenue (INR)"
)
grid(nx = NA, ny = NULL, col = "gray90", lty = "dotted")
dev.off()

# 2. Stock vs Predicted Demand Chart & CSV Report
if (nrow(products) > 0) {
  units_sold <- vapply(products$id, function(pid) {
    if (nrow(active_orders) == 0) return(0)
    sub_o <- active_orders[active_orders$product_id == pid, ]
    sum(as.numeric(sub_o$quantity), na.rm = TRUE)
  }, numeric(1))

  low_thresh <- as.numeric(products$low_stock_threshold)
  low_thresh[is.na(low_thresh)] <- 10
  predicted_demand <- round(units_sold * 1.25 + low_thresh * 0.5 + 5)

  intel_df <- data.frame(
    id = products$id,
    name = products$name,
    category = products$category,
    stock = products$stock,
    units_sold = units_sold,
    predicted_demand = predicted_demand,
    stringsAsFactors = FALSE
  )
  write.csv(intel_df, file.path(script_dir, "r_inventory_intelligence.csv"), row.names = FALSE)

  top_n <- head(intel_df, 8)
  mat <- rbind(top_n$stock, top_n$predicted_demand)
  png(file.path(graphs_dir, "stock_vs_demand.png"), width = 900, height = 500, res = 120)
  par(mar = c(7, 4, 4, 2))
  barplot(
    mat,
    beside = TRUE,
    names.arg = substr(top_n$name, 1, 14),
    las = 2,
    col = c("#1b8a3e", "#f59e0b"),
    border = NA,
    main = "R Analytics: Current Stock vs Forecasted Demand",
    ylab = "Units"
  )
  legend("topright", legend = c("Current Stock", "Predicted Demand"), fill = c("#1b8a3e", "#f59e0b"), bty = "n")
  dev.off()
}

cat("R inventory analytics completed.\n")
