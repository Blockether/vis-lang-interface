(ns vis-lang-interface.results
  "Build result maps for the Vis language-result schema.")

(defn diagnostic
  "Add the default rule and check the diagnostic level."
  [{:keys [level] :as row}]
  (when-not (#{"error" "warning" "info"} level)
    (throw (ex-info "Use diagnostic level error, warning, or info." {})))
  (merge {:rule ""} row))

(defn format-result [fields]
  (merge {:source "", :is-written false, :lines-added 0, :lines-removed 0
          :command [], :chosen-by ""}
         fields))

(defn- diagnostic-counts [rows]
  (let [n (frequencies (map :level rows))]
    {:errors (get n "error" 0), :warnings (get n "warning" 0)}))

(defn lint-result
  "Derive the verdict and counts from :diagnostics unless explicitly set."
  [{:keys [diagnostics] :as fields}]
  (merge {:files 0, :command [], :chosen-by "", :is-clean (empty? diagnostics)}
         (diagnostic-counts diagnostics)
         fields))

(defn syntax-result [{:keys [diagnostics] :as fields}]
  (merge {:files 0, :is-clean (empty? diagnostics)} fields))

(defn test-failure [fields] fields)
(defn coverage-gap [fields] fields)

(defn- percent [covered total]
  (if (zero? total)
    0.0
    ;; Match Python round(x, 1): round the exact value of the binary double.
    (let [value (/ (* 100.0 covered) total)]
      (.doubleValue (.setScale (java.math.BigDecimal. (double value))
                               1 java.math.RoundingMode/HALF_EVEN)))))

(defn- percentages [{:keys [covered total branches-covered branches-total] :as fields}]
  (assoc fields :percent (percent covered total)
                :branch-percent (when (pos? branches-total)
                                  (percent branches-covered branches-total))))

(defn file-coverage [fields]
  (percentages (merge {:branches-covered 0, :branches-total 0, :gaps []} fields)))

(defn coverage-result
  "Sort files by coverage and derive totals unless explicitly set."
  [{:keys [files] :as fields}]
  (let [rows (map file-coverage files)
        totals (into {} (map (fn [k] [k (reduce + (map k rows))]))
                     [:covered :total :branches-covered :branches-total])]
    (percentages
     (assoc (merge {:report ""} totals fields)
            :files (vec (sort-by (juxt :percent (comp - :total) :path) rows))))))

(defn test-result
  "Set the test verdict from :failed unless explicitly set."
  [{:keys [failed] :as fields}]
  (merge {:failures [], :output "", :is-passed (= 0 failed), :coverage nil} fields))

(defn build-artifact [fields] (merge {:size-bytes 0} fields))

(defn build-result
  "Set counts from :diagnostics. An error prevents a successful build."
  [{:keys [diagnostics is-built] :or {is-built true} :as fields}]
  (let [result (merge {:artifacts [], :diagnostics [], :duration-ms 0, :output ""}
                      (diagnostic-counts diagnostics)
                      fields)]
    (assoc result :is-built (and (boolean is-built) (zero? (:errors result))))))

(defn repl-result [fields] (merge {:code "", :repairs []} fields))
(defn repl-session [fields] (merge {:detail ""} fields))
