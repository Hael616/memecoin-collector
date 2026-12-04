def get_token_changes(wallet_address: str, transaction: dict) -> list[dict]:

    meta = transaction.get('meta')

    if not meta:
        return []

    
    pre_balances = meta.get("preTokenBalances") or []
    post_balances = meta.get("postTokenBalances") or []

    pre_by_account = {
        item["accountIndex"]: item for item in pre_balances if item.get("owner") == wallet_address
    }

    changes = []

    for post in post_balances:
        
        if post.get("owner") != wallet_address:
            continue

        account_index = post['accountIndex']

        pre = pre_by_account.get(account_index)

        if pre:
              pre_amount = int(
                pre["uiTokenAmount"]["amount"]
            )
        else:
            pre_amount = 0

        post_amount = int(
            post["uiTokenAmount"]["amount"])  

        difference = post_amount - pre_amount

        if difference == 0:
            continue

        changes.append({
            "mint": post['mint'],
            "amount": difference,
            "decimals": post["uiTokenAmount"]["decimals"]
        })

        return changes


