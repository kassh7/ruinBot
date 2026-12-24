# Wrapped stopword lists

Vendored, unmodified `stopwords-*.txt` files from Stopwords ISO, available
under the MIT license (see `LICENSE`). Both lists are loaded locally; no
runtime download or external processing of Discord messages is required.

- Hungarian: [stopwords-iso/stopwords-hu](https://github.com/stopwords-iso/stopwords-hu/tree/0b0faacb8cbde083488966c63b5b0e389563ec14)
- English: [stopwords-iso/stopwords-en](https://github.com/stopwords-iso/stopwords-en/tree/ccc8898188850d8fb019d5f69c14a6635c3bd115)

Wrapped adds a small set of common chat filler and applies case- and
accent-insensitive stopword matching to accommodate informal Hungarian
spelling. Actual retained words keep their original accents.
