(ns vis-lang-interface.parity
  (:require [cheshire.core :as json]
            [clojure.string :as str]
            [clojure.walk :as walk]
            [vis-lang-interface.changes :as changes]
            [vis-lang-interface.results :as r]))

(def fixture-file "../tests/fixtures/parity.json")

(defn fixture [] (json/parse-string (slurp fixture-file) #(keyword (str/replace % "_" "-"))))

(defn- wire [data]
  (walk/postwalk (fn [x]
                   (if (map? x) (update-keys x #(str/replace (name %) "-" "_")) x))
                 data))

(defn record-results
  [{:keys [diagnostic format-result lint-result syntax-result test-failure coverage-gap
           file-coverage coverage-result test-result build-artifact build-result
           repl-result repl-session]}]
  (let [row (r/diagnostic diagnostic)
        gap (r/coverage-gap coverage-gap)
        file (r/file-coverage (assoc file-coverage :gaps [gap]))
        file2 (r/file-coverage {:path "other.py", :covered 4, :total 10})
        coverage (r/coverage-result (assoc coverage-result :files [file file2]))
        failure (r/test-failure test-failure)
        artifact (r/build-artifact build-artifact)]
    {:diagnostic row
     :format-result (r/format-result format-result)
     :lint-result (r/lint-result (assoc lint-result :diagnostics [row]))
     :syntax-result (r/syntax-result (assoc syntax-result :diagnostics [row]))
     :test-failure failure
     :coverage-gap gap
     :file-coverage file
     :coverage-result coverage
     :test-result (r/test-result (assoc test-result :coverage coverage :failures [failure]))
     :build-artifact artifact
     :build-result (r/build-result (assoc build-result :artifacts [artifact] :diagnostics [row]))
     :repl-result (r/repl-result repl-result)
     :repl-session (r/repl-session repl-session)}))

(defn -main [& _]
  (let [{:keys [results line-changes]} (fixture)]
    (println (json/generate-string
              (wire {:results (record-results results)
                     :line-changes (mapv (fn [{:keys [before after]}]
                                           (changes/line-changes before after))
                                         line-changes)})))))
