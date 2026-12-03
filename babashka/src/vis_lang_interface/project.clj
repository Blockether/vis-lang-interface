(ns vis-lang-interface.project
  "Find source files and normalize tool arguments."
  (:require [babashka.fs :as fs]
            [clojure.string :as str]
            [vis-lang-interface.host :as host]))

(def ignored-directories
  #{".cpcache" ".git" ".gradle" ".hg" ".mypy_cache" ".pytest_cache" ".ruff_cache"
    ".shadow-cljs" ".svn" ".tox" ".venv" "__pycache__" "build" "dist"
    "node_modules" "target" "venv"})

(def path-aliases {:path :paths, :file :paths, :files :paths})

(defn- path-value? [x]
  (or (string? x) (instance? java.nio.file.Path x) (instance? java.io.File x)))

(defn string-list
  "Return a vector of path strings. Treat one string or path as one entry."
  [value]
  (cond
    (nil? value) []
    (path-value? value) [(str value)]
    (or (sequential? value) (set? value))
    (mapv #(if (path-value? %)
             (str %)
             (throw (ex-info "Expected a string or a path." {})))
          value)
    :else (throw (ex-info "Expected a string or a list of strings." {}))))

(defn aliased
  "Map alternate option keys to their canonical keys. Reject a duplicate value."
  [spellings options]
  (reduce-kv (fn [m key value]
               (let [canonical (get spellings key key)]
                 (when (contains? m canonical)
                   (throw (ex-info (str "Pass " (name canonical) " only once.") {})))
                 (assoc m canonical value)))
             {} options))

(defn absolute-path
  "Resolve a path relative to the calling workspace, not the SDK process directory."
  [path]
  (let [p (fs/expand-home (fs/path path))]
    (if (fs/absolute? p) p (fs/path (host/workspace-root) p))))

(defn- resolved-path [path]
  (if (fs/exists? path)
    (fs/real-path path)
    (if-let [parent (fs/parent path)]
      (fs/normalize (fs/path (resolved-path parent) (fs/file-name path)))
      (fs/normalize path))))

(defn project-root
  "Return the nearest directory with a project marker, or the starting directory."
  [start markers]
  (let [start (resolved-path (absolute-path start))
        here (if (fs/regular-file? start) (fs/parent start) start)]
    (or (some #(when (some (fn [marker] (fs/exists? (fs/path % marker))) markers) %)
              (take-while some? (iterate fs/parent here)))
        here)))

(defn- listed [directory]
  (try (sort-by fs/file-name (fs/list-dir directory))
       (catch java.io.IOException _ [])))

(defn- walk [directory suffixes]
  (lazy-seq
   (let [[dirs files]
         ((juxt filter remove) fs/directory? (listed directory))]
     (concat (filter (fn [p]
                       (let [name (fs/file-name p), i (str/last-index-of name ".")]
                         (and i (pos? i) (< i (dec (count name)))
                              (suffixes (subs name i)) (fs/regular-file? p))))
                     files)
             (mapcat #(walk % suffixes)
                     (remove (fn [p] (or (ignored-directories (fs/file-name p))
                                         (fs/sym-link? p)))
                             dirs))))))

(defn source-files
  "Return sorted absolute paths. Do not follow directory symlinks in a walk."
  ([paths suffixes] (source-files paths suffixes {}))
  ([paths suffixes {:keys [limit] :or {limit 5000}}]
   (let [wanted (set suffixes)]
     (loop [entries (seq (string-list paths)), found #{}]
       (if-let [entry (first entries)]
         (let [start (fs/real-path (absolute-path entry))]
           (cond
             (fs/regular-file? start) (recur (next entries) (conj found start))
             (nil? (fs/parent start))
             (throw (ex-info (str "Refusing to search the filesystem root " start
                                  ". Name a project directory or its files.") {}))
             :else
             (let [[done files] (reduce (fn [[_ acc] path]
                                          (if (>= (count acc) limit)
                                            (reduced [true acc])
                                            [false (conj acc path)]))
                                        [false found] (walk start wanted))]
               (if done (vec (sort files)) (recur (next entries) files)))))
         (vec (take limit (sort found))))))))
