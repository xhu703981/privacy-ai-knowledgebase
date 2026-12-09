# Who can read the data

The only requirement is that the company operating this product cannot read documents, questions, or answers.

The vault is a process on the user's machine. The passphrase and the SQLCipher key stay in that process. Search runs there. The process then sends the question and the retrieved passages to the Chutes API with the user's own Chutes key.

The company does not run a server on this path. A copy of the database is ciphertext. Chutes receives the prompt (the question and the top passages) and produces the answer inside its TEE. Chutes sees that prompt. The company does not.
