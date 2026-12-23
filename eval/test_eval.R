# Usage: Rscript eval/test_eval.R      (needs the testthat package)
library(testthat)
source("eval/agreement.R"); source("eval/recall.R")

test_that("agreement and kappa match a worked example", {
  # 20 both yes, 5 yes/no, 10 no/yes, 15 both no: agreement 0.70, chance 0.50, kappa 0.40
  r <- agreement(rep(c("yes", "yes", "no", "no"), c(20, 5, 10, 15)), rep(c("yes", "no", "yes", "no"), c(20, 5, 10, 15)))
  expect_equal(r$observed, 0.70)
  expect_equal(r$kappa, 0.40)
  expect_equal(unname(r$table["yes", "no"]), 5)
})

test_that("kappa is undefined when both judges always say the same", {
  expect_true(is.na(agreement(rep("no", 5), rep("no", 5))$kappa))
})

test_that("recall is split by track, 'both' counts in each, and the interval is Wilson's", {
  d <- data.frame(track = rep(c("resistance", "omics", "both"), c(10, 15, 5)), found = c(rep(1, 9), 0, rep(1, 13), 0, 0, rep(1, 5)))
  r <- recall_table(d)
  expect_equal(r$found, c(27, 14, 18))
  expect_equal(r$n, c(30, 15, 20))
  expect_equal(c(r$ci_low[1], r$ci_high[1]), c(74.4, 96.5))   # known value for 27/30
})
