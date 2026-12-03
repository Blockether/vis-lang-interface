(ns vis-lang-interface.test-runner
  (:require [clojure.test :as t]
            [vis-lang-interface.lib-test]))

(defn -main [& _]
  (let [{:keys [fail error]} (t/run-tests 'vis-lang-interface.lib-test)]
    (when (pos? (+ fail error)) (System/exit 1))))
