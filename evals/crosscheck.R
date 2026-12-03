# Recompute the same inputs with base R. Usage: Rscript crosscheck.R <folder>
folder <- commandArgs(trailingOnly = TRUE)[1]
read <- function(name) read.csv(file.path(folder, name))
out <- data.frame(check = character(), case = integer(), item = character(), r = double())
add <- function(check, case, item, value) {
  out[nrow(out) + 1, ] <<- list(check, case, item, as.numeric(value))
}

split <- read("split.csv")
for (i in seq_len(nrow(split))) {
  s <- split[i, ]
  test <- chisq.test(c(s$control, s$treatment), p = c(s$share_control, 1 - s$share_control))
  add("split check", i, "p value", test$p.value)
}

yes_no <- read("yes_no.csv")
for (i in seq_len(nrow(yes_no))) {
  s <- yes_no[i, ]
  # correct = FALSE turns off the continuity correction, to match Python
  ci <- prop.test(c(s$x_treatment, s$x_control), c(s$n_treatment, s$n_control),
                  conf.level = 1 - s$alpha, correct = FALSE)$conf.int
  add("yes/no range", i, "low", ci[1])
  add("yes/no range", i, "high", ci[2])
}

values <- read("number_values.csv")
alphas <- read("number.csv")
for (i in seq_len(nrow(alphas))) {
  v <- values[values$case == i, ]
  ci <- t.test(v$value[v$group == "treatment"], v$value[v$group == "control"],
               var.equal = FALSE, conf.level = 1 - alphas$alpha[i])$conf.int
  add("number range", i, "low", ci[1])
  add("number range", i, "high", ci[2])
}

success <- read("size_success.csv")
for (i in seq_len(nrow(success))) {
  s <- success[i, ]
  n <- power.prop.test(p1 = s$p1, p2 = s$p2, power = s$power, sig.level = s$alpha,
                       tol = 1e-10)$n
  add("size: yes/no success", i, "users per group", ceiling(n))
}

guard <- read("size_guardrail.csv")
for (i in seq_len(nrow(guard))) {
  s <- guard[i, ]
  # A shift test with the limit as the difference. R uses the t distribution.
  n <- power.t.test(delta = s$limit, sd = s$sd, power = s$power, sig.level = s$alpha,
                    tol = 1e-10)$n
  add(paste("size:", s$kind, "guardrail"), i, "users per group", ceiling(n))
}

write.csv(out, file.path(folder, "r_output.csv"), row.names = FALSE)
cat(R.version.string, "\n")
