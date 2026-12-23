# Share of benchmark papers that the searches find, with 95% confidence intervals.
# Usage: Rscript eval/recall.R [tune|test]     after python3 scripts/check_recall.py --split ...

# d: data frame with columns track (resistance, omics, both) and found (0/1)
recall_table <- function(d) {
  parts <- list(all = d, resistance = d[d$track %in% c("resistance", "both"), ],
                omics = d[d$track %in% c("omics", "both"), ])
  do.call(rbind, lapply(names(parts), function(name) {
    x <- parts[[name]]
    if (!nrow(x)) return(NULL)
    ci <- suppressWarnings(prop.test(sum(x$found), nrow(x), correct = FALSE))$conf.int   # Wilson interval
    data.frame(track = name, found = sum(x$found), n = nrow(x),
               recall = round(100 * mean(x$found), 1),
               ci_low = round(100 * ci[1], 1), ci_high = round(100 * ci[2], 1))
  }))
}

if (sys.nframe() == 0) {
  args <- commandArgs(trailingOnly = TRUE)
  part <- if (length(args)) match.arg(args[1], c("tune", "test")) else "tune"
  file <- file.path("eval", paste0("recall_", part, ".csv"))
  if (!file.exists(file)) stop(file, " does not exist: run python3 scripts/check_recall.py --split ", part)
  d <- read.csv(file, colClasses = c(pmid = "character"), encoding = "UTF-8")
  cat(sprintf("Recall on the %s papers (percent)\n", part))
  print(recall_table(d), row.names = FALSE)
}
