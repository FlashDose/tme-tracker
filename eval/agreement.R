# Do two judges make the same select / not select decisions?
# Usage: Rscript eval/agreement.R          compares the model with the AI reference
#        Rscript eval/agreement.R user     compares the model with your own labels
# After a change of model or rules, run python3 scripts/score_eval.py first.

# Wilson interval; the warning concerns the p-value, which is not used
wilson <- function(x, n) as.numeric(suppressWarnings(prop.test(x, n, correct = FALSE))$conf.int)

# a, b: "yes"/"no" for the same papers, in the same order
agreement <- function(a, b) {
  tab <- table(reference = factor(a, c("yes", "no")), model = factor(b, c("yes", "no")))
  n <- sum(tab)
  observed <- sum(diag(tab)) / n
  expected <- sum(rowSums(tab) * colSums(tab)) / n^2   # agreement by chance alone
  kappa <- if (expected == 1) NA else (observed - expected) / (1 - expected)
  list(table = tab, n = n, agree = sum(diag(tab)), observed = observed,
       ci = wilson(sum(diag(tab)), n), kappa = kappa)
}

show_agreement <- function(title, a, b) {
  r <- agreement(a, b)
  cat(sprintf("\n%s\n", title))
  print(r$table)
  cat(sprintf("agreement %d/%d = %.1f%% (95%% CI %.1f-%.1f%%), Cohen's kappa %.2f\n",
              r$agree, r$n, 100 * r$observed, 100 * r$ci[1], 100 * r$ci[2], r$kappa))
}

main <- function(args) {
  read <- function(f) read.csv(file.path("eval", f), colClasses = "character", encoding = "UTF-8")
  model <- read("model_decisions.csv")
  if (length(args) && args[1] == "user") {
    user <- read("labels_user.csv")
    user$answer <- tolower(trimws(user$select_yes_no))
    if (any(!user$answer %in% c("yes", "no", ""))) stop("select_yes_no must be yes or no")
    d <- merge(user[user$answer != "", c("key", "answer")], model[model$selected != "", ], by = "key")
    if (!nrow(d)) stop("no labels yet: fill in select_yes_no in eval/labels_user.csv")
    show_agreement(sprintf("Model against your labels (%d of %d test papers)", nrow(d), nrow(user)),
                   d$answer, d$selected)
  } else {
    d <- merge(read("reference_ai.csv")[, c("key", "selected")], model, by = "key", suffixes = c("_ref", ""))
    for (part in c("tune", "test")) {
      x <- d[d$split == part, ]
      done <- x$selected != ""
      show_agreement(sprintf("%s: model against the AI reference (%d of %d papers decided)",
                             part, sum(done), nrow(x)), x$selected_ref[done], x$selected[done])
    }
    cat("\nBoth judges are AI models: agreement shows that the rules are applied consistently,\n",
        "not that the decisions are right.\n", sep = "")
  }
}

if (sys.nframe() == 0) main(commandArgs(trailingOnly = TRUE))
