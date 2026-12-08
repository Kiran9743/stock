# AWS EKS production deployment guide

This guide deploys the OrderBlock starter to EKS in `ap-south-1`, RDS PostgreSQL,
ECR, ALB, ACM and Route 53. Adjust the region, domain, account ID and instance sizes.
Costs begin when paid resources are created. Use a test environment first.

## 0. Local tools and AWS identity

Install AWS CLI v2, kubectl, eksctl, Helm, Docker and jq. Configure an IAM identity
with permission to create VPC/EKS/IAM/ECR/RDS/Secrets Manager/ACM/Route 53 resources.

```bash
aws --version
eksctl version
kubectl version --client
helm version
aws sts get-caller-identity
export AWS_REGION=ap-south-1
export CLUSTER=orderblock-prod
export DB_ID=orderblock-pg
export NAMESPACE=orderblock
export DOMAIN=YOUR_DOMAIN
export AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
```

## 1. Register a domain

Buy a domain through Route 53 Registered Domains or another registrar. If using
another registrar, create a Route 53 public hosted zone and set the registrar's
nameservers to the four NS records Route 53 gives you.

```bash
aws route53 list-hosted-zones-by-name --dns-name "$DOMAIN"
```

Do not create a DNS record until the ALB hostname is available.

## 2. Create EKS cluster

This example creates a managed node group across multiple AZs. Review instance pricing
and select a supported EKS Kubernetes version in your chosen region.

```bash
cat > cluster.yaml <<EOF
apiVersion: eksctl.io/v1alpha5
kind: ClusterConfig
metadata:
  name: ${CLUSTER}
  region: ${AWS_REGION}
  version: "1.37"
availabilityZones:
  - ap-south-1a
  - ap-south-1b
managedNodeGroups:
  - name: app-ng
    instanceType: t3.large
    desiredCapacity: 2
    minSize: 2
    maxSize: 4
    privateNetworking: true
    volumeSize: 40
    labels:
      workload: orderblock
EOF

eksctl create cluster -f cluster.yaml
aws eks update-kubeconfig --name "$CLUSTER" --region "$AWS_REGION"
kubectl get nodes -o wide
```

If that Kubernetes version is not supported in the selected region, replace it with a
currently supported version from `aws eks describe-cluster-versions` / EKS documentation.

## 3. Create RDS PostgreSQL in private subnets

For production, use a DB subnet group spanning at least two private subnets. The
simplified command below creates a DB subnet group from private subnet IDs tagged
by eksctl. Verify subnet IDs and route tables before running.

```bash
VPC_ID=$(aws eks describe-cluster --name "$CLUSTER" --region "$AWS_REGION" --query 'cluster.resourcesVpcConfig.vpcId' --output text)
aws ec2 describe-subnets --filters "Name=vpc-id,Values=$VPC_ID" \
  --query 'Subnets[*].[SubnetId,AvailabilityZone,MapPublicIpOnLaunch,Tags]' --output table
```

Identify two private subnet IDs and set them:

```bash
export PRIVATE_SUBNET_1=subnet-xxxxxxxx
export PRIVATE_SUBNET_2=subnet-yyyyyyyy
aws rds create-db-subnet-group --db-subnet-group-name orderblock-private-db \
  --db-subnet-group-description "OrderBlock private DB subnets" \
  --subnet-ids "$PRIVATE_SUBNET_1" "$PRIVATE_SUBNET_2" --region "$AWS_REGION"
```

Create a security group for RDS and allow PostgreSQL only from the EKS node security
group or a dedicated backend security group. Do not allow 5432 from 0.0.0.0/0.

```bash
DB_SG=$(aws ec2 create-security-group --group-name orderblock-rds-sg \
  --description "OrderBlock RDS PostgreSQL" --vpc-id "$VPC_ID" \
  --query GroupId --output text)
NODE_SG=$(aws eks describe-cluster --name "$CLUSTER" --region "$AWS_REGION" \
  --query 'cluster.resourcesVpcConfig.clusterSecurityGroupId' --output text)
aws ec2 authorize-security-group-ingress --group-id "$DB_SG" \
  --protocol tcp --port 5432 --source-group "$NODE_SG"
```

Generate a strong DB password and store it in Secrets Manager. Keep the value out of
shell history and terminal logs. The following uses a prompt:

```bash
DB_PASSWORD=$(openssl rand -hex 24)
echo "Generated DB password. Store it securely; do not commit or paste it into chat."
aws secretsmanager create-secret --name orderblock/prod/database \
  --secret-string "{\"username\":\"orderblock_app\",\"password\":\"$DB_PASSWORD\"}" \
  --region "$AWS_REGION"
```

Create the RDS instance (adjust class/storage/backup window for expected load):

```bash
aws rds create-db-instance \
  --db-instance-identifier "$DB_ID" \
  --engine postgres --engine-version 16 \
  --db-instance-class db.t4g.medium \
  --allocated-storage 50 --storage-type gp3 \
  --db-name orderblock --master-username orderblock_app \
  --master-user-password "$DB_PASSWORD" \
  --db-subnet-group-name orderblock-private-db \
  --vpc-security-group-ids "$DB_SG" \
  --no-publicly-accessible --storage-encrypted \
  --backup-retention-period 7 --multi-az \
  --region "$AWS_REGION"

aws rds wait db-instance-available --db-instance-identifier "$DB_ID" --region "$AWS_REGION"
RDS_ENDPOINT=$(aws rds describe-db-instances --db-instance-identifier "$DB_ID" \
  --region "$AWS_REGION" --query 'DBInstances[0].Endpoint.Address' --output text)
echo "RDS endpoint: $RDS_ENDPOINT"
```

Note: verify that PostgreSQL 16 and the selected instance class are available in your
region before provisioning. RDS Multi-AZ materially increases cost. For a lower-cost
test environment, use a smaller class and disable Multi-AZ, then enable it before launch.

## 4. Create ECR repositories

```bash
for repo in orderblock-api orderblock-web; do
  aws ecr create-repository --repository-name "$repo" --image-scanning-configuration scanOnPush=true --region "$AWS_REGION" || true
done
```

## 5. Build and push images manually (first deployment)

Run from the project root:

```bash
aws ecr get-login-password --region "$AWS_REGION" | docker login \
  --username AWS --password-stdin "$AWS_ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com"

docker build -t orderblock-api:initial ./backend
docker tag orderblock-api:initial "$AWS_ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com/orderblock-api:initial"
docker push "$AWS_ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com/orderblock-api:initial"

docker build -t orderblock-web:initial ./frontend
docker tag orderblock-web:initial "$AWS_ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com/orderblock-web:initial"
docker push "$AWS_ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com/orderblock-web:initial"
```

## 6. Install AWS Load Balancer Controller

Associate the cluster OIDC provider and install the controller IAM service account.
Use the official AWS instructions and current IAM policy for your controller release.
The command below follows the eksctl IRSA path.

```bash
eksctl utils associate-iam-oidc-provider --cluster "$CLUSTER" --region "$AWS_REGION" --approve
curl -o iam_policy.json https://raw.githubusercontent.com/kubernetes-sigs/aws-load-balancer-controller/v3.6.3/docs/install/iam_policy.json
aws iam create-policy --policy-name AWSLoadBalancerControllerIAMPolicy --policy-document file://iam_policy.json
```

Set the account ID and create the service account. If the policy already exists, fetch its ARN.

```bash
export LBC_POLICY_ARN="arn:aws:iam::$AWS_ACCOUNT_ID:policy/AWSLoadBalancerControllerIAMPolicy"
eksctl create iamserviceaccount --cluster "$CLUSTER" --region "$AWS_REGION" \
  --namespace kube-system --name aws-load-balancer-controller \
  --attach-policy-arn "$LBC_POLICY_ARN" --override-existing-serviceaccounts --approve

helm repo add eks https://aws.github.io/eks-charts
helm repo update
helm install aws-load-balancer-controller eks/aws-load-balancer-controller \
  -n kube-system --set clusterName="$CLUSTER" \
  --set serviceAccount.create=false \
  --set serviceAccount.name=aws-load-balancer-controller \
  --version 3.6.3
kubectl get deployment -n kube-system aws-load-balancer-controller
```

## 7. Create ACM certificate

For ALB HTTPS, request the certificate in the same AWS region as the ALB:

```bash
CERT_ARN=$(aws acm request-certificate --domain-name "$DOMAIN" \
  --subject-alternative-names "www.$DOMAIN" \
  --validation-method DNS --region "$AWS_REGION" \
  --query CertificateArn --output text)
echo "$CERT_ARN"
aws acm describe-certificate --certificate-arn "$CERT_ARN" --region "$AWS_REGION"
```

Create the DNS validation CNAME records shown by `describe-certificate` in Route 53
(or at your registrar DNS), then wait for ACM status `ISSUED`.

## 8. Configure app secrets

Create one JSON secret containing all backend runtime secrets. Use the RDS endpoint and
a strong application SECRET_KEY. Use the Upstox token and Razorpay Test Mode keys first.

```bash
read -s -p "Application SECRET_KEY: " APP_SECRET; echo
read -s -p "Upstox access token: " UPSTOX_TOKEN; echo
read -s -p "Razorpay key ID: " RZP_KEY; echo
read -s -p "Razorpay key secret: " RZP_SECRET; echo
read -s -p "Razorpay monthly plan ID: " RZP_PLAN; echo
read -s -p "Razorpay webhook secret: " RZP_WEBHOOK; echo
read -s -p "RDS password: " DB_PASSWORD; echo

DB_URL="postgresql+psycopg://orderblock_app:${DB_PASSWORD}@${RDS_ENDPOINT}:5432/orderblock?sslmode=require"
SECRET_JSON=$(jq -n \
  --arg secret "$APP_SECRET" --arg db "$DB_URL" --arg up "$UPSTOX_TOKEN" \
  --arg kid "$RZP_KEY" --arg ks "$RZP_SECRET" --arg plan "$RZP_PLAN" --arg wh "$RZP_WEBHOOK" \
  '{SECRET_KEY:$secret,DATABASE_URL:$db,UPSTOX_ACCESS_TOKEN:$up,RAZORPAY_KEY_ID:$kid,RAZORPAY_KEY_SECRET:$ks,RAZORPAY_PLAN_ID:$plan,RAZORPAY_WEBHOOK_SECRET:$wh}')
aws secretsmanager create-secret --name orderblock/prod/app --secret-string "$SECRET_JSON" --region "$AWS_REGION"
```

For this initial deployment, materialize the secret as a Kubernetes Secret from Secrets
Manager. This is a controlled bootstrap step; for ongoing rotation, install External
Secrets Operator with a dedicated IRSA role and sync the secret automatically.

```bash
aws secretsmanager get-secret-value --secret-id orderblock/prod/app --region "$AWS_REGION" \
  --query SecretString --output text > /tmp/orderblock-secret.json
kubectl create namespace orderblock --dry-run=client -o yaml | kubectl apply -f -
kubectl create secret generic orderblock-secrets -n orderblock \
  --from-env-file=<(jq -r 'to_entries|map("\(.key)=\(.value|tostring)")|.[]' /tmp/orderblock-secret.json) \
  --dry-run=client -o yaml | kubectl apply -f -
shred -u /tmp/orderblock-secret.json 2>/dev/null || rm -f /tmp/orderblock-secret.json
```

Kubernetes Secrets are base64-encoded, not encrypted by default in every cluster
configuration. Enable EKS envelope encryption with KMS, restrict RBAC, and preferably
use External Secrets Operator for production secret sync. Never commit secrets to Git.

## 9. Deploy Kubernetes resources

Update the image references, domain, certificate ARN and database endpoint in the
manifests. Ensure `DATABASE_URL` is set in the ConfigMap only if it contains no password;
the preferred setup is to store it in `orderblock-secrets` instead. Remove DATABASE_URL
from the ConfigMap and put the full connection string into the secret.

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/configmap.yaml
kubectl apply -f k8s/backend.yaml
kubectl apply -f k8s/frontend.yaml
kubectl apply -f k8s/hpa.yaml
kubectl apply -f k8s/ingress.yaml

kubectl get pods,svc,ingress -n orderblock
kubectl rollout status deployment/orderblock-api -n orderblock
kubectl rollout status deployment/orderblock-web -n orderblock
```

Before applying ingress, replace `YOUR_DOMAIN` and `REPLACE_ACM_CERTIFICATE_ARN`.
The ALB hostname appears in `kubectl get ingress -n orderblock`.

## 10. Route 53 DNS

After ALB provisioning:

```bash
ALB_DNS=$(kubectl get ingress orderblock -n orderblock -o jsonpath='{.status.loadBalancer.ingress[0].hostname}')
echo "$ALB_DNS"
```

Create an A/AAAA Alias record in the Route 53 hosted zone pointing to the ALB.
Use the Route 53 console or `aws route53 change-resource-record-sets`; select the
ALB hosted-zone ID for the ALB's region. Add both apex and `www` if required.

## 11. GitHub Actions CI/CD with OIDC

Create ECR repos and a GitHub OIDC provider (`token.actions.githubusercontent.com`,
audience `sts.amazonaws.com`). Create a GitHub Actions IAM role whose trust policy
restricts `sub` to your exact repo and `ref:refs/heads/main`; grant only ECR push,
`eks:DescribeCluster`, and the required EKS access entry. Do not store AWS access keys
in GitHub.

Create a cluster access entry for the deploy role and associate a deployment policy
appropriate to your cluster governance. For a simple dedicated app cluster, a cluster
admin access policy is easy to test but broader than least privilege; prefer a scoped
Kubernetes RBAC role for production.

Add GitHub repository variable/secret:
`AWS_GITHUB_ACTIONS_ROLE_ARN=arn:aws:iam::<account>:role/<role>`

The workflow at `.github/workflows/deploy.yml` builds immutable SHA-tagged images,
pushes to ECR, and updates EKS deployments. Set its `AWS_REGION`, `EKS_CLUSTER`, and
namespace values to your environment.

## 12. Smoke tests and operations

```bash
kubectl get pods -n orderblock
kubectl logs deployment/orderblock-api -n orderblock --tail=100
kubectl get ingress -n orderblock
curl -I "https://$DOMAIN"
curl "https://$DOMAIN/api/health"
```

Monitor EKS node/pod CPU and memory, RDS CPU/connections/storage, ALB 4xx/5xx,
application error rates, and Razorpay webhook failures. Configure backups, RDS
deletion protection, log retention, alerts, vulnerability scans and disaster recovery.

## Important app-specific work before public launch

- This starter app currently uses SQLAlchemy `create_all`; add Alembic migrations before production schema changes.
- Add database connection pooling and validate the RDS TLS certificate chain.
- Implement Redis in application code before deploying a Redis service; it is not currently used by the app.
- Add subscription entitlement middleware to restrict Pro-only APIs/features. The current subscription webhook is a starter and must be hardened for idempotency, event ordering, cancellation-at-period-end, proration and exact billing-period expiry.
- Upstox market data: verify your API entitlement and legal rights to display/redistribute to end users. Do not assume a personal access token permits redistribution.
- Use a dedicated production Razorpay account/keys only after full Test Mode validation.
- Use WAF, rate limits, email verification, password reset, audit logging and security review before opening registration publicly.
