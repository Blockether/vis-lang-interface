(ns vis-lang-interface.lib-test
  (:require [babashka.fs :as fs]
            [babashka.process :as proc]
            [clojure.string :as str]
            [clojure.test :refer [deftest is]]
            [vis.extension :as sdk]
            [vis-lang-interface.core :as core]
            [vis-lang-interface.parity :as parity]
            [vis-lang-interface.process :as process]
            [vis-lang-interface.project :as project]
            [vis-lang-interface.results :as results]
            [vis-lang-interface.runtime :as runtime]))

(deftest changes
  (doseq [{:keys [before after result]} (:line-changes (parity/fixture))]
    (is (= result (core/line-changes before after))))
  (is (= [0 0] (core/line-changes "" ""))))

(deftest project-helpers
  (fs/with-temp-dir [root {}]
    (let [p #(fs/path root %)]
      (fs/create-dirs (p "src/deep"))
      (fs/create-dirs (p "src/node_modules"))
      (doseq [f ["package.json" "src/a.js" "src/.js" "src/deep/b.js" "src/node_modules/c.js"]]
        (spit (str (p f)) ""))
      (fs/create-sym-link (p "src/loop") (p "src"))
      (binding [sdk/*host-call* (fn [op _] (when (= :workspace-root op) (str root)))]
        (is (= (fs/real-path root) (core/project-root "src/a.js" ["package.json"])))
        (is (= (fs/real-path (p "src")) (core/project-root "src/a.js" ["missing"])))
        (is (= (fs/path (fs/real-path root) "missing") (core/project-root "missing" [])))
        (is (= ["src/a.js"] (core/string-list "src/a.js")))
        (is (= [(str (p "src/a.js"))] (core/string-list (p "src/a.js"))))
        (is (= [] (core/string-list nil)))
        (is (= {:paths ["a.js"]} (core/aliased project/path-aliases {:file ["a.js"]})))
        (is (thrown-with-msg? Exception #"only once"
                              (core/aliased project/path-aliases {:file "a.js", :path "b.js"})))
        (is (thrown? Exception (core/string-list [true])))
        (is (= ["a.js" "b.js"] (mapv fs/file-name (core/source-files "src" [".js"]))))
        (is (= ["a.js"] (mapv fs/file-name (core/source-files "src" [".js"] {:limit 1}))))
        (is (= ["package.json"] (mapv fs/file-name (core/source-files "package.json" [".js"]))))
        (is (thrown? Exception (core/source-files "missing" [".js"])))
        (is (thrown-with-msg? Exception #"filesystem root" (core/source-files "/" [".js"])))))))

(deftest result-shapes
  (let [rows (parity/record-results (:results (parity/fixture)))]
    (is (= 13 (count rows)))
    (is (false? (:is-built (:build-result rows))))
    (doseq [row [(rows :file-coverage) (rows :coverage-result)]]
      (is (not-any? #(contains? row %) [:percent :branch-percent])))
    ;; Both shares round to 50.0. Python uses the larger total first.
    (is (= ["big.py" "small.py"]
           (->> (results/coverage-result
                 {:files [{:path "small.py", :covered 101, :total 202}
                          {:path "big.py", :covered 1251, :total 2501}]})
                :files (mapv :path))))
    (is (= ["other.py" "sample.py"] (mapv :path (get-in rows [:coverage-result :files]))))
    (is (thrown-with-msg? Exception #"diagnostic level" (results/diagnostic {:level "fatal"})))))

(defn- with-test-host [body]
  (fs/with-temp-dir [root {}]
    (let [state (fs/create-dir (fs/path root "state"))
          children (atom {}), calls (atom [])
          terminate! (fn [id]
                       (when-let [child (get @children id)]
                         (proc/destroy-tree child)
                         (deref child 2000 nil)))
          snapshot (fn [id child secs]
                     (let [result (deref child (long (Math/ceil (* secs 1000))) nil)]
                       (let [out (slurp (str (fs/path root (str id ".log"))))]
                         (if (nil? result)
                           {"id" id, "status" "running", "out" out}
                           {"id" id, "status" "exited", "exit" (:exit result), "out" out}))))
          host (fn [op payload]
                 (swap! calls conj [op payload])
                 (case op
                   :workspace-root (str root)
                   :temp-dir (str root)
                   :state-dir (str state)
                   :shell (let [[line {:keys [cwd env shell-id timeout-secs]}] payload
                                id (or shell-id (str (random-uuid)))
                                log (fs/path root (str id ".log"))
                                _ (spit (str log) "")
                                opts (cond-> {:dir cwd, :out :string, :err (fs/file log)}
                                       env (assoc :extra-env env))
                                child (proc/process ["/bin/bash" "-c" line] opts)]
                            (swap! children assoc id child)
                            (snapshot id child timeout-secs))
                   :shell-attach (when-let [child (get @children payload)]
                                   (let [row (snapshot payload child 0)]
                                     (when (= "running" (get row "status")) row)))
                   :shell-wait (let [[id secs] payload] (snapshot id (get @children id) secs))
                   :shell-cancel (terminate! payload)
                   (throw (ex-info (str "Unknown test operation " op) {}))))]
      (try (binding [sdk/*host-call* host] (body root calls))
           (finally (doseq [id (keys @children)] (terminate! id)))))))

(deftest jailed-process
  (with-test-host
    (fn [root calls]
      (let [work (fs/path root "src")
            grants [(str work)]]
        (fs/create-dir work)
        (let [argv ["/bin/sh" "-c" "cat; printf '%s' \"$1\" >&2; exit 4" "test" "'$; other"]
              result (process/run argv {:cwd "src", :stdin "output\r\n🙂\n", :timeout-s 2
                                        :read-only [work]})
              [_ [_ opts]] (first (filter #(= :shell (first %)) @calls))]
          (is (= argv (:command result)))
          (is (= 4 (:exit-code result)))
          (is (false? (:is-ok result)))
          (is (= "output\r\n🙂\n" (:out result)))
          (is (= "'$; other" (:err result)))
          (is (= (str work) (:cwd opts)))
          (is (= 0 (:timeout-secs opts)))
          (is (= grants (:read-only opts)))
          (is (str/starts-with? (first (:read-write opts)) (str root)))
          (is (not (fs/exists? (first (:read-write opts))))))
        (let [spawned (process/spawn ["/bin/true"] {:read-only ["src"]})
              [_ [_ opts]] (peek @calls)]
          (is (= grants (:read-only opts)))
          (is (some? (:id spawned))))
        (is (= root (process/temp-dir)))
        (is (fs/absolute? (process/tool-path "sh")))
        (is (thrown-with-msg? Exception #"Install sample"
                              (process/tool-path "vis-no-such-sample" "Install sample.")))
        (is (thrown-with-msg? Exception #"is not on PATH" (process/run ["vis-no-such-sample"])))
        (is (thrown-with-msg? Exception #"did not finish" (process/run ["sleep" "10"] {:timeout-s 0.1})))
        (is (some #(= :shell-cancel (first %)) @calls))))))

(deftest jailed-runtime
  (with-test-host
    (fn [root calls]
      (let [loop-code (str "printf 'worker log\\n' >&2; "
                           "while IFS= read -r line; do "
                           "printf 'not a reply\\n{}\\n%s\\n' \"$line\"; done")
            grants [(fs/path root "state")]
            worker (runtime/start ["/bin/sh" "-c" loop-code]
                                  {:shell-id "known", :read-only grants})]
        (try
          (let [[_ [_ opts]] (last (filter #(= :shell (first %)) @calls))]
            (is (= "known" (:shell-id opts)))
            (is (= (mapv str grants) (:read-only opts))))
          (is (runtime/running? worker))
          (is (= (fs/path root "state") (fs/parent (:directory worker))))
          (is (thrown-with-msg? Exception #"uses this shell ID"
                                (runtime/start ["/bin/true"] {:shell-id "known"})))
          (is (= {"id" 1, "value" "réply ☕"}
                 (runtime/request worker {:id 1, :value "réply ☕"} 3 {:wants 1})))
          (let [text (apply str (repeat 14000 "α🙂"))]
            (is (= {"id" 2, "value" text}
                   (runtime/request worker {:id 2, :value text} 3 {:wants 2}))))
          (is (= ["worker log"] (runtime/log-tail worker)))
          (is (thrown-with-msg? Exception #"did not answer"
                                (runtime/request worker {:id 1} 0.2 {:wants 6})))
          (is (false? (runtime/running? worker)))
          (is (thrown-with-msg? Exception #"stopped before" (runtime/request worker {})))
          (is (not (fs/exists? (:directory worker))))
          (is (some #{[:shell-cancel "known"]} @calls))
          (finally (runtime/stop worker)))))))
