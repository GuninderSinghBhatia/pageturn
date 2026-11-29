from keyword_search import Bm25, fuse, tokens


def test_tokens_lowercases_splits_and_drops_stopwords():
    assert tokens("What is a Tokenizer? It's GPT-4's!") == ["tokenizer", "gpt", "4"]


def test_bm25_ranks_the_passage_with_the_rare_word_first():
    docs = ["the cat sat on the mat", "a tokenizer splits words into tokens", "the dog sat"]
    assert Bm25(docs).top(tokens("what does a tokenizer do"), 3)[0][0] == 1


def test_bm25_skips_passages_with_no_query_word():
    docs = ["alpha beta", "gamma delta"]
    assert [i for i, _ in Bm25(docs).top(tokens("alpha"), 5)] == [0]


def test_bm25_prefers_shorter_passage_for_the_same_count():
    docs = ["lora " + "filler " * 50, "lora adapters"]
    assert Bm25(docs).top(tokens("lora"), 2)[0][0] == 1


def test_bm25_allowed_filters_passages():
    docs = ["lora one", "lora two"]
    assert [i for i, _ in Bm25(docs).top(tokens("lora"), 5, allowed=lambda i: i == 1)] == [1]


def test_fuse_rewards_passages_found_by_both_lists():
    # 7 is 2nd in both lists, so it beats 1 and 9, which are each first in only one.
    assert fuse([[1, 7, 3], [9, 7, 4]], 3)[0] == 7


def test_fuse_keeps_order_for_a_single_list():
    assert fuse([[5, 2, 8]], 3) == [5, 2, 8]


def test_fuse_weight_lets_one_list_win():
    # Unweighted, 7 (2nd in both lists) beats 5 (1st in the third list only); weight 2 turns that round.
    rankings = [[1, 7], [9, 7], [5]]
    assert fuse(rankings, 1) == [7]
    assert fuse(rankings, 1, weights=[1, 1, 2]) == [5]
