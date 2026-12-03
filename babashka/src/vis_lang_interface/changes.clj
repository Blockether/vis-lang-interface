(ns vis-lang-interface.changes
  "Count the lines a formatter added and removed."
  (:require [clojure.set :as set]
            [clojure.string :as str])
  (:import [java.math BigInteger]))

(defn- lines [text]
  (let [parts (str/split text #"\n" -1), last-line (peek parts)]
    (cond-> (pop parts) (seq last-line) (conj [last-line]))))

(defn- trim-ends [old newer]
  (let [n (count old), m (count newer), size (min n m)
        head (loop [i 0]
               (if (and (< i size) (= (old i) (newer i))) (recur (inc i)) i))
        tail (loop [i 0]
               (if (and (< (+ head i) size)
                        (= (old (- n i 1)) (newer (- m i 1))))
                 (recur (inc i)) i))]
    [(subvec old head (- n tail)) (subvec newer head (- m tail)) (+ head tail)]))

(defn- reduce-lines [old newer]
  (let [[old newer kept] (trim-ends old newer)
        shared (set/intersection (set old) (set newer))
        [old newer more] (trim-ends (filterv shared old) (filterv shared newer))]
    [old newer (+ kept more)]))

(defn- bit-parallel [shorter longer]
  (let [size (count longer)
        positions (reduce-kv (fn [m j line] (update m line (fnil conj []) j)) {} longer)
        repeated (count (filter #(next %) (vals positions)))]
    (when (<= (* repeated size) 268435456)
      (let [masks (update-vals positions
                              (fn [js]
                                (if (next js)
                                  (reduce (fn [^BigInteger mask j] (.setBit mask j))
                                          BigInteger/ZERO js)
                                  (first js))))
            ^BigInteger full (.subtract (.shiftLeft BigInteger/ONE size) BigInteger/ONE)
            ^BigInteger last-row
            (reduce (fn [^BigInteger row line]
                      (let [mask (masks line)
                            ^BigInteger mask (if (instance? BigInteger mask)
                                               mask
                                               (.shiftLeft BigInteger/ONE mask))
                            match (.and mask row)]
                        (.and full (.or (.add row match) (.subtract row match)))))
                    full shorter)]
        (- size (.bitCount last-row))))))

(defn- lower-bound [tails j]
  (loop [lo 0, hi (count tails)]
    (if (< lo hi)
      (let [mid (quot (+ lo hi) 2)]
        (if (< (tails mid) j) (recur (inc mid) hi) (recur lo mid)))
      lo)))

(defn- sparse [old newer]
  (let [left (frequencies old), right (frequencies newer)
        cost (fn [line] (* (left line) (right line)))
        chosen (loop [lines (seq (sort-by (juxt cost pr-str) (keys left)))
                      remaining 1000000, chosen #{}]
                 (if-let [line (first lines)]
                   (let [n (cost line)]
                     (if (<= n remaining)
                       (recur (next lines) (- remaining n) (conj chosen line))
                       chosen))
                   chosen))
        positions (reduce-kv (fn [m j line] (cond-> m (chosen line) (update line conj j)))
                             {} newer)]
    (count (reduce (fn [tails line]
                     (reduce (fn [tails j] (assoc tails (lower-bound tails j) j))
                             tails (positions line)))
                   [] old))))

(defn line-changes
  "Return [added removed]. A change to the final newline counts as a line edit."
  [before after]
  (if (= before after)
    [0 0]
    (let [old (lines before), newer (lines after)
          [left right ends] (reduce-lines old newer)
          [shorter longer] (sort-by count [left right])
          exact (when (<= (* (count shorter) (inc (quot (count longer) 1800))) 2000000)
                  (bit-parallel shorter longer))
          kept (+ ends (or exact (sparse left right)))]
      [(- (count newer) kept) (- (count old) kept)])))
